"""Measure the on-Pi live Vosk, PC decision, and actual PDF path."""

import argparse
import json
import math
from pathlib import Path
from queue import SimpleQueue
import re
import statistics
import subprocess
import sys
import tempfile
import threading
from time import perf_counter, sleep
from urllib.error import URLError
from urllib.request import urlopen
import wave


RATE = 16_000
CHUNK_FRAMES = 640
TAIL_CHUNKS = 5
START_PAGE = 15
PAGE_COUNT = 30
POLL_SECONDS = 0.010
PROJECT = Path.home() / "Project/voice-remote"
BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT))

from audio import pcm_to_wave, start_recording, stop_recording
from decision_client import classify_speech
from keyboard import VirtualKeyboard
from live_speech import LiveEnglishRecognizer


def out(*args):
    return subprocess.check_output(args, text=True, timeout=4).strip()


def milliseconds(seconds):
    return round(seconds * 1000, 3)


def sleep_until(target):
    delay = target - perf_counter()
    if delay > 0:
        sleep(delay)


def read_wav(path):
    with wave.open(str(path), "rb") as clip:
        if (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"Expected 16kHz mono PCM16: {path}")
        return clip.readframes(clip.getnframes())


def capture(recognizer, pcm, path):
    if path.exists():
        raise FileExistsError(path)
    path.touch()
    startup = perf_counter()
    recognizer.start(path)
    recognizer_ms = milliseconds(perf_counter() - startup)
    start = perf_counter() + .050
    release = start + len(pcm) / (2 * RATE)
    tail_deadline = release + TAIL_CHUNKS * CHUNK_FRAMES / RATE
    status = SimpleQueue()
    producer_written = []

    def write_in_real_time():
        try:
            frames = 0
            with path.open("ab", buffering=0) as raw:
                for offset in range(0, len(pcm), CHUNK_FRAMES * 2):
                    chunk = pcm[offset:offset + CHUNK_FRAMES * 2]
                    frames += len(chunk) // 2
                    scheduled = start + frames / RATE
                    sleep_until(scheduled)
                    raw.write(chunk)
                    producer_written.append((scheduled, perf_counter()))
                for n in range(1, TAIL_CHUNKS + 1):
                    scheduled = release + n * CHUNK_FRAMES / RATE
                    sleep_until(scheduled)
                    raw.write(bytes(2 * CHUNK_FRAMES))
                    producer_written.append((scheduled, perf_counter()))
        except OSError as exc:
            status.put(exc)
        else:
            status.put(None)

    writer = threading.Thread(target=write_in_real_time)
    writer.start()
    try:
        writer.join()
        if error := status.get():
            raise error
        wrap_started = perf_counter()
        wav = pcm_to_wave(path)
        finish_started = perf_counter()
        transcript = recognizer.recognize(wav)
        stt_ended = perf_counter()
        wav.unlink()
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        recognizer.cancel()
        raise
    return {
        "text": transcript,
        "audio_ms": milliseconds(len(pcm) / (2 * RATE)),
        "recognizer_start_ms_excluded": recognizer_ms,
        "tail_expected_ms": milliseconds(tail_deadline - release),
        "tail_written_ms": milliseconds(producer_written[-1][1] - release),
        "producer_schedule_max_lag_ms": milliseconds(max(actual - scheduled for scheduled, actual in producer_written)),
        "wav_wrap_ms": milliseconds(finish_started - wrap_started),
        "finish_call_ms": milliseconds(stt_ended - finish_started),
        "stt_residual_after_tail_ms": milliseconds(stt_ended - tail_deadline),
        "release_to_stt_ms": milliseconds(stt_ended - release),
        "wall_release": release,
    }


def current_window():
    return out("xdotool", "getwindowfocus")


def title(window):
    return out("xdotool", "getwindowname", window)


def slide_page(window, filename):
    window_title = title(window)
    match = re.fullmatch(rf"{re.escape(filename)} - (\d+)/{PAGE_COUNT}", window_title)
    if not match:
        raise RuntimeError(f"Invalid test PDF window title: {window_title!r}")
    return int(match[1])


def assert_focus(window):
    if current_window() != window:
        raise RuntimeError("Focus changed during replay; keyboard input cancelled")


def wait_for_page(window, filename, expected, timeout=1.2):
    deadline = perf_counter() + timeout
    while perf_counter() < deadline:
        if slide_page(window, filename) == expected:
            return perf_counter()
        sleep(POLL_SECONDS)
    return None


def page_after(action, target):
    return {"NEXT": START_PAGE + 1, "PREVIOUS": START_PAGE - 1,
            "NONE": START_PAGE, "GOTO": target}[action]


def play_one(case, model_name, recognizer, keyboard, window, filename, pcm_path, wav_path):
    assert_focus(window)
    if slide_page(window, filename) != START_PAGE:
        keyboard.send_page(START_PAGE)
        if wait_for_page(window, filename, START_PAGE) is None:
            raise RuntimeError("Could not reset PDF to the test start page")

    timing = capture(recognizer, read_wav(wav_path), pcm_path)
    release = timing.pop("wall_release")
    transcript = timing.pop("text")
    error = None
    classify_started = perf_counter()
    try:
        reply = classify_speech(transcript, case["page_count"], "en", model=model_name)
    except ConnectionError as exc:
        reply, error = None, str(exc)
    classified = perf_counter()
    if type(reply) is int:
        action, page = "GOTO", reply
    elif reply in ("NEXT", "PREVIOUS"):
        action, page = reply, None
    else:
        action, page = "NONE", None

    key_finished = changed_at = None
    if action != "NONE":
        assert_focus(window)
        if action == "GOTO":
            keyboard.send_page(page)
        else:
            keyboard.step_page(action)
        key_finished = perf_counter()
        changed_at = wait_for_page(window, filename, page_after(action, page))
    else:
        sleep(.25)
    actual_title = title(window)
    actual_page = slide_page(window, filename)
    wanted_action, wanted_page = case["expected_action"], case["expected_page"]
    predicted_correct = (action, page) == (wanted_action, wanted_page)
    pdf_correct = actual_page == page_after(wanted_action, wanted_page)
    pdf_changed = actual_page != START_PAGE
    return {
        **case, **timing,
        "transcript": transcript,
        "classification_ms": milliseconds(classified - classify_started),
        "release_to_decision_ms": milliseconds(classified - release),
        "action": action,
        "page": page,
        "expect_pdf_page": page_after(wanted_action, wanted_page),
        "actual_pdf_page": actual_page,
        "actual_pdf_title": actual_title,
        "pdf_changed": pdf_changed,
        "release_to_key_ms": milliseconds(key_finished - release) if key_finished else None,
        "release_to_visible_ms": milliseconds(changed_at - release) if changed_at and pdf_changed else None,
        "predicted_correct": predicted_correct,
        "pdf_correct": pdf_correct,
        "correct": predicted_correct and pdf_correct and error is None,
        "error": error,
    }


def mic_growth(device):
    print("Sampling audio file growth briefly (0.7 seconds)", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "sample-growth.pcm"
        began = perf_counter()
        stream = start_recording(path, device)
        entries = []
        try:
            for idx in range(18):
                sleep_until(began + idx * .040)
                entries.append({"elapsed_ms": milliseconds(perf_counter() - began),
                                "bytes": path.stat().st_size if path.exists() else 0})
        finally:
            code = stop_recording(stream)
        grew = any(b["bytes"] > a["bytes"] > 0 for a, b in zip(entries, entries[1:]))
        return {"device": device, "grew_while_recording": grew, "stop_code": code, "samples": entries}


def distribution(values):
    numbers = sorted(values)
    if not numbers:
        return None
    return {"n": len(numbers), "min": numbers[0], "p50": round(statistics.median(numbers), 3),
            "p95": numbers[math.ceil(len(numbers) * .95) - 1], "max": numbers[-1]}


def summary(rows):
    moves = [row for row in rows if row["expected_action"] != "NONE"]
    negatives = [row for row in rows if row["expected_action"] == "NONE"]
    correct_moves = [row for row in moves if row["correct"]]
    requested = ("tail_written_ms", "stt_residual_after_tail_ms", "wav_wrap_ms", "finish_call_ms",
                 "release_to_stt_ms", "classification_ms", "release_to_decision_ms",
                 "producer_schedule_max_lag_ms")
    return {
        "cases": len(rows),
        "correct": sum(row["correct"] for row in rows),
        "moves_correct": len(correct_moves),
        "moves_expected": len(moves),
        "false_activations": sum(row["action"] != "NONE" or row["pdf_changed"] for row in negatives),
        "negative_cases": len(negatives),
        "wrong_executed_moves": sum(row["action"] != "NONE" and not row["correct"] for row in moves),
        "missed_moves": sum(row["action"] == "NONE" for row in moves),
        "errors": sum(row["error"] is not None for row in rows),
        **{metric: distribution(row[metric] for row in rows) for metric in requested},
        "correct_release_to_visible_ms": distribution(row["release_to_visible_ms"] for row in correct_moves if row["release_to_visible_ms"] is not None),
    }


def ready(model):
    try:
        with urlopen(f"http://127.0.0.1:18765/health/{model}", timeout=6):
            return True
    except (OSError, URLError):
        return False


def hardware():
    return {metric: out("vcgencmd", command) for metric, command in (
        ("temp", "measure_temp"), ("throttled", "get_throttled")
    )}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", choices=("gemma", "kev"), default=["gemma", "kev"])
    parser.add_argument("--alsa-device", default="plughw:CARD=Device,DEV=0")
    parser.add_argument("--cases", type=Path, default=BASE / "manifest.json")
    parser.add_argument("--out", type=Path, default=BASE / "pi-vosk-results.json")
    parser.add_argument("--skip-mic", action="store_true")
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
    report = {"manifest": str(args.cases), "start_page": START_PAGE, "initial_hardware": hardware(), "chunk_frames": CHUNK_FRAMES,
              "tail_chunks": TAIL_CHUNKS, "models": {}}
    models = [name for name in args.models if ready(name)]
    report["unavailable"] = [name for name in args.models if name not in models]
    if not models:
        raise RuntimeError("No PC decision endpoints available")
    print("Models:", models, report["initial_hardware"], flush=True)
    recognizer = LiveEnglishRecognizer(PROJECT / "model")
    destination = args.out
    window = current_window()
    filename = "test-slides.pdf"
    original_page = slide_page(window, filename)
    report["original_page"] = original_page
    with tempfile.TemporaryDirectory(dir=BASE) as scratch, VirtualKeyboard() as keyboard:
        stage = Path(scratch)
        try:
            for model in models:
                print("Started", model, flush=True)
                rows = []
                for case in cases:
                    pcm_path = stage / f"{model}-{case['id']}.pcm"
                    row = play_one(case, model, recognizer, keyboard, window, filename, pcm_path, args.cases.parent / case["wav"])
                    pcm_path.unlink()
                    rows.append(row)
                    print(case["id"], model, row["action"], row["actual_pdf_page"], row["correct"],
                          row["release_to_decision_ms"], row["release_to_visible_ms"], flush=True)
                report["models"][model] = {"summary": summary(rows), "cases": rows}
                print(json.dumps(report["models"][model]["summary"], ensure_ascii=False), flush=True)
                destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            if current_window() == window:
                keyboard.send_page(original_page)
                if wait_for_page(window, filename, original_page) is None:
                    raise RuntimeError("Could not restore the original PDF page")
                print(f"Restored PDF to {original_page}/{PAGE_COUNT}", flush=True)
    if not args.skip_mic:
        try:
            report["mic_growth"] = mic_growth(args.alsa_device)
        except OSError as exc:
            report["mic_growth"] = {"error": str(exc)}
        print("Microphone growth:", report["mic_growth"], flush=True)
    report["final_hardware"] = hardware()
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
