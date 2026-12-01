"""단일 버튼 3단 제스처(클릭·더블클릭·홀드 PTT)와 발표 타이머 리모컨."""
from dataclasses import asdict
import json
from pathlib import Path
from queue import Queue
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
import wave

import mygpio as GPIO
from alsa_meter import AlsaStreamMeter
from audio import pcm_to_wave, start_recording, stop_recording, wait_for_capture
from decision_client import get_command
from gesture import GestureReader
from status_indicator import TimerLedController
from timer_overlay import standalone_overlay
from voice_tools import PAGE_ACTIONS

BUTTON_PIN = 17
LED_PIN = 18
STALE_MESSAGE = "명령 처리 생략: 판단 중 버튼 조작으로 페이지가 이동됨."

# 버튼 스레드와 음성 워커가 동시에 가상 키보드를 누르지 않게 보호한다.
keyboard_lock = threading.Lock()


def check_mic_stats(stats):
    """커널 USB 오디오 통계를 출력하고, 무음이면 생략 사유를 돌려준다."""
    print("MicStats " + json.dumps({
        "seq": stats.capture_seq, "frames": stats.pcm_frames, "windows": stats.total_windows,
        "active_windows": stats.active_windows, "clip_windows": stats.clip_windows,
        "peak_pct": round(stats.peak_percent, 1), "rate": stats.stream_rate,
    }, ensure_ascii=False), flush=True)
    if not stats.supported:
        return None
    if stats.pcm_frames == 0:
        return "마이크 입력 없음"
    if stats.active_windows == 0:
        return "기준 에너지를 넘은 발화 구간 없음"
    if stats.clip_windows >= 3:
        print(f"MicWarning 입력 포화 감지 ({stats.clip_windows}/{stats.total_windows} 구간). "
              "마이크 거리를 조금 띄우세요.", flush=True)
    return None


def record_ptt_utterance(path, device, meter, reader):
    """버튼을 누르고 있는 동안 녹음하고, 정상 발화면 뗀 시각을 돌려준다."""
    prev_seq = None
    if meter.available:
        prev = meter.read_stats()
        prev_seq = prev.capture_seq if prev is not None else None

    mic = start_recording(path, device)
    ready = False
    released_at = None
    try:
        if reader.check_released(0):
            released_at = time.monotonic()
        else:
            ready = wait_for_capture(mic, path)
            if reader.check_released(0):
                released_at = time.monotonic()
                ready = False

        if ready:
            GPIO.output(LED_PIN, GPIO.HIGH)
            try:
                led_level = GPIO.read_output(LED_PIN)
            except (OSError, RuntimeError):
                led_level = "unknown"
            print(f"Recording started. LED={led_level}", flush=True)
            while mic.poll() is None:
                if reader.check_released(0.01):
                    released_at = time.monotonic()
                    break
    finally:
        try:
            GPIO.output(LED_PIN, GPIO.LOW)
        finally:
            status = stop_recording(mic, 0.2 if released_at is not None else 0)
        print("Recording stopped", flush=True)

    reason = None
    if meter.available:
        stats = meter.read_stats()
        if stats is not None and prev_seq is not None and stats.capture_seq != prev_seq:
            reason = check_mic_stats(stats)

    if released_at is None:
        reader.wait_release()

    if reason is None:
        if not ready:
            reason = "마이크 입력 없음"
        elif released_at is None:
            reason = "녹음 시간 초과"
        elif status:
            reason = f"녹음 오류 {status}"
    if reason:
        print(f"명령 처리 생략: {reason}.", flush=True)
        return None
    return released_at


def process_audio(path, args, model, keyboard, released_at, is_stale=None):
    """녹음된 PCM을 WAV로 바꾸고 음성 명령을 판단해 실행한다."""
    wav = pcm_to_wave(path)
    if args.voice_tools is not None:
        command = args.voice_tools.decide(wav)
        if command is not None and command.action in PAGE_ACTIONS:
            with keyboard_lock:
                if is_stale is not None and is_stale():
                    print(STALE_MESSAGE, flush=True)
                    return
                sent = args.voice_tools.execute(command, keyboard)
        else:
            sent = args.voice_tools.execute(command, keyboard)
        result = {
            "command": asdict(command) if command else None,
            "executed": sent,
            "after_release_ms": round((time.monotonic() - released_at) * 1000),
            "calls": args.voice_tools.client.calls,
        }
        print("ToolResult " + json.dumps(result, ensure_ascii=False), flush=True)
        return

    text = model.recognize(wav)
    print(f"STT result={text!r}", flush=True)
    command = get_command(text, args)
    if command is None:
        print("No valid page command", flush=True)
        return
    with keyboard_lock:
        if is_stale is not None and is_stale():
            print(STALE_MESSAGE, flush=True)
            return
        sent = keyboard.send_command(command)
    if sent:
        delay = time.monotonic() - released_at
        print(f"Page {command} keys sent {delay * 1000:.0f} ms after release", flush=True)
    else:
        print("PDF window unavailable; no keys sent.", flush=True)


def poll_timer(timer, led, notice, stop_event):
    """단독 실행 시 발표 타이머 상태와 적색 LED(GPIO23) 예약을 동기화한다."""
    last_status = None
    while not stop_event.is_set():
        events = timer.poll_events()
        state = timer.snapshot()
        if led is not None:
            led.sync(state)
        status = (state["revision"], state["remaining_seconds"])
        if status != last_status:
            print("TimerStatus " + json.dumps(state), flush=True)
            last_status = status
        for event in events:
            print(f"TimerEvent {event}", flush=True)
            if notice is not None:
                notice(event, state)
        timer.wait(0.05)


def run_buttons(args, model, keyboard, directory):
    GPIO.setup(BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)
    events = GPIO.open_event_queue(BUTTON_PIN, GPIO.BOTH, bouncetime=40)
    reader = GestureReader(events)
    alsa_device = getattr(args, "alsa_device", "default")
    jobs = Queue()
    nav_seq = 0  # 버튼으로 직접 페이지를 넘긴 횟수

    def voice_worker():
        while True:
            job = jobs.get()
            if job is None:
                return
            path, released_at, start_seq = job
            try:
                process_audio(path, args, model, keyboard, released_at,
                              is_stale=lambda: nav_seq != start_seq)
            except Exception as error:
                print("ToolError " + str(error), flush=True)
            finally:
                path.unlink(missing_ok=True)
                path.with_suffix(".wav").unlink(missing_ok=True)

    with AlsaStreamMeter(alsa_device) as meter:
        worker = threading.Thread(target=voice_worker, name="voice-worker")
        worker.start()
        try:
            print("Ready. Click: next, double-click: previous, hold: speak.", flush=True)
            seq = 0
            while True:
                action = reader.next_action()
                if action in ("NEXT", "PREVIOUS"):
                    with keyboard_lock:
                        sent = keyboard.send_command(action)
                        if sent:
                            nav_seq += 1
                    if sent:
                        print(f"Button {action} keys sent", flush=True)
                    else:
                        print("PDF window unavailable; no keys sent.", flush=True)
                elif action == "PTT_START":
                    seq += 1
                    path = Path(directory) / f"utterance-{seq}.pcm"
                    try:
                        released_at = record_ptt_utterance(path, alsa_device, meter, reader)
                    except (OSError, ValueError, EOFError, wave.Error, subprocess.SubprocessError) as error:
                        print("ToolError " + str(error), flush=True)
                        released_at = None
                    if released_at is None:
                        path.unlink(missing_ok=True)
                    else:
                        jobs.put((path, released_at, nav_seq))
        finally:
            jobs.put(None)
            worker.join()


def run_remote(args, model):
    from keyboard import VirtualKeyboard

    with TemporaryDirectory() as directory, VirtualKeyboard() as keyboard:
        GPIO.setup(LED_PIN, GPIO.OUT)
        try:
            GPIO.output(LED_PIN, GPIO.LOW)
            if args.voice_tools is None or getattr(args.voice_tools.timer, "external_status", False):
                run_buttons(args, model, keyboard, directory)
                return

            timer = args.voice_tools.timer
            timer_pin = getattr(args, "timer_led_pin", 23)
            led = TimerLedController(GPIO, timer_pin) if (timer_pin > 0 and timer_pin != LED_PIN) else None
            try:
                with standalone_overlay() as notice:
                    args.voice_tools.timer_notice = notice
                    stop_event = threading.Event()
                    thread = threading.Thread(target=poll_timer, args=(timer, led, notice, stop_event),
                                              name="timer-status")
                    thread.start()
                    try:
                        run_buttons(args, model, keyboard, directory)
                    finally:
                        stop_event.set()
                        timer.wake()
                        thread.join()
            finally:
                if led is not None:
                    led.close()
        finally:
            try:
                GPIO.output(LED_PIN, GPIO.LOW)
            finally:
                GPIO.cleanup()


if __name__ == "__main__":
    from desktop.remote_cli import main
    main(run_remote)
