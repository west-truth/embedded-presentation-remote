"""W11 버튼 콜백 실습을 이용한 PDF 리모컨과 발표 타이머."""
from contextlib import ExitStack
from dataclasses import asdict
import json
import subprocess
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from audio import pcm_to_wave, start_recording, stop_recording, wait_for_capture
from decision_client import get_command

BUTTON_PIN = 17
LED_PIN = 18
button_down = False


def button_callback(pin):
    import mygpio as GPIO
    global button_down
    button_down = GPIO.input(pin) == GPIO.HIGH


def record_while_pressed(path, args, indicator=None):
    """녹음이 끝나면 버튼을 뗀 시각을 돌려준다. 쓸 수 없는 녹음은 None이다."""
    import mygpio as GPIO

    mic = start_recording(path, args.alsa_device)
    try:
        ready = wait_for_capture(mic, path)
        if ready:
            if indicator:
                indicator.set_recording(True)
            else:
                GPIO.output(LED_PIN, GPIO.HIGH)
            print(f"Recording started. LED={GPIO.read_output(LED_PIN)}", flush=True)

        while button_down and mic.poll() is None:
            time.sleep(0.01)
        released_at = time.monotonic()
        timed_out = button_down  # 버튼을 계속 누른 채 녹음이 먼저 끝났다.
        if indicator:
            indicator.set_recording(False)
        else:
            GPIO.output(LED_PIN, GPIO.LOW)
        status = stop_recording(mic, 0.2)
        print("Recording stopped", flush=True)
    finally:
        try:
            if mic.poll() is None:
                stop_recording(mic)
        finally:
            if indicator:
                indicator.set_recording(False)
            else:
                GPIO.output(LED_PIN, GPIO.LOW)

    if not ready:
        reason = "마이크 입력 없음"
    elif timed_out:
        reason = "녹음 시간 초과"
    elif status:
        reason = f"녹음 오류 {status}"
    else:
        return released_at
    print(f"명령 처리 생략: {reason}.", flush=True)
    return None


def process_audio(path, args, model, keyboard, released_at):
    wav = pcm_to_wave(path)
    if args.voice_tools is not None:
        command = args.voice_tools.decide(wav)
        sent = args.voice_tools.execute(command, keyboard)
        print("ToolResult " + json.dumps({"command": asdict(command) if command else None,
                                         "executed": sent,
                                         "after_release_ms": round((time.monotonic() - released_at) * 1000),
                                         "calls": args.voice_tools.client.calls},
                                        ensure_ascii=False), flush=True)
    else:
        text = model.recognize(wav)
        print(f"STT result={text!r}", flush=True)
        command = get_command(text, args)
        if command is None:
            print("No valid page command", flush=True)
        elif keyboard.send_command(command):
            delay = time.monotonic() - released_at
            print(f"Page {command} keys sent {delay * 1000:.0f} ms after release", flush=True)
        else:
            print("PDF window unavailable; no keys sent.", flush=True)


def run_remote(args, model):
    import mygpio as GPIO
    from keyboard import VirtualKeyboard

    with TemporaryDirectory() as directory, VirtualKeyboard() as keyboard, ExitStack() as cleanup:
        path = Path(directory) / "command.pcm"
        GPIO.setup(LED_PIN, GPIO.OUT)
        indicator = None
        try:
            GPIO.output(LED_PIN, GPIO.LOW)
            if args.voice_tools is not None:
                from status_indicator import StatusIndicator
                timer = args.voice_tools.timer
                timer_notice = None
                if not getattr(timer, "external_status", False):
                    from timer_overlay import standalone_overlay
                    timer_notice = cleanup.enter_context(standalone_overlay())
                    args.voice_tools.timer_notice = timer_notice
                indicator = StatusIndicator(GPIO, LED_PIN, timer, timer_notice=timer_notice)
                indicator.start()
            GPIO.setup(BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)
            GPIO.add_event_detect(BUTTON_PIN, GPIO.BOTH, callback=button_callback, bouncetime=40)
            print("Ready. Hold the button while speaking.", flush=True)

            while True:
                # 1. 버튼을 기다린다.
                while not button_down:
                    time.sleep(0.01)
                # 2. 누르는 동안 LED를 켜고 녹음한다.
                try:
                    released_at = record_while_pressed(path, args, indicator)
                    # 3. 원음으로 도구를 고르거나 기존 로컬 모드를 실행한다.
                    if released_at is not None:
                        process_audio(path, args, model, keyboard, released_at)
                except (OSError, ValueError, EOFError, wave.Error, subprocess.SubprocessError) as error:
                    print("ToolError " + str(error), flush=True)
                while button_down:  # 5초 제한 뒤에도 누르고 있으면 한 번 뗄 때까지 기다린다.
                    time.sleep(0.01)
        finally:
            if indicator:
                indicator.close()
            GPIO.output(LED_PIN, GPIO.LOW)
            GPIO.cleanup()


if __name__ == "__main__":
    from desktop.remote_cli import main
    main(run_remote)
