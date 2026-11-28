"""Replay the saved 16 kHz WAVs through STT, the PC model, uinput and the sample PDF."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.request import urlopen
import wave

from audio import SpeechRecognizer, pcm_to_wave
from decision_client import classify_speech
from keyboard import VirtualKeyboard


def xd(*args):
    return subprocess.check_output(["xdotool", *args], text=True).strip()


def visible_page(window):
    title = xd("getwindowname", window)
    match = re.fullmatch(r"test-slides\.pdf - (\d+)/30", title)
    if not match:
        raise RuntimeError(f"Expected the 30-page demo PDF, found {title!r}")
    return int(match[1])


def wait_page(window, expected):
    deadline = time.monotonic() + 2
    while visible_page(window) != expected:
        if time.monotonic() > deadline:
            raise RuntimeError(f"Expected visible page {expected}, found {visible_page(window)}")
        time.sleep(.025)


class ObservedKeyboard:
    def __init__(self, keyboard, window):
        self.keyboard = keyboard
        self.window = window
        self.action = "NONE"
        self.page = None

    def check_focus(self):
        if xd("getwindowfocus") != self.window:
            raise RuntimeError("Demo PDF lost focus")

    def send_page(self, page):
        self.check_focus()
        self.action, self.page = "GOTO", page
        self.keyboard.send_page(page)

    def step_page(self, direction):
        self.check_focus()
        self.action = direction
        self.keyboard.step_page(direction)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--language", choices=("en", "ko"), default="en")
    parser.add_argument("--pc-model", choices=("kev", "gemma"), default="kev")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    with urlopen("http://127.0.0.1:18765/health/" + args.pc_model, timeout=4) as response:
        print("PC model", response.read().decode(), flush=True)
    cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
    model = SpeechRecognizer(args.model_dir, args.threads, 30, args.language)
    window = xd("getwindowfocus")
    original = visible_page(window)
    rows = []
    with VirtualKeyboard() as keyboard, tempfile.TemporaryDirectory() as tmp:
        pcm = Path(tmp) / "command.pcm"
        try:
            for case in cases:
                if case["locale"] != args.language:
                    continue
                observer = ObservedKeyboard(keyboard, window)
                observer.check_focus()
                keyboard.send_page(15)
                wait_page(window, 15)
                with wave.open(str(args.cases.parent / case["wav"]), "rb") as sound:
                    if (sound.getnchannels(), sound.getsampwidth(), sound.getframerate()) != (1, 2, 16000):
                        raise ValueError("Expected mono PCM16 at 16 kHz")
                    pcm.write_bytes(sound.readframes(sound.getnframes()))
                start = time.monotonic()
                text = model.recognize(pcm_to_wave(pcm))
                command = classify_speech(text, 30, args.language, args.pc_model)
                if command in ("NEXT", "PREVIOUS"):
                    observer.step_page(command)
                elif command is not None:
                    observer.send_page(command)
                target = {"NEXT": 16, "PREVIOUS": 14, "NONE": 15, "GOTO": observer.page}[observer.action]
                wait_page(window, target)
                rows.append({"id": case["id"], "action": observer.action, "page": observer.page,
                             "pdf_page": target, "ms": round(1000 * (time.monotonic() - start)),
                             "correct": (observer.action, observer.page) ==
                                        (case["expected_action"], case["expected_page"])})
                print(rows[-1], flush=True)
        finally:
            if xd("getwindowfocus") == window:
                keyboard.send_page(original)
                wait_page(window, original)
    args.output.write_text(json.dumps(rows, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
