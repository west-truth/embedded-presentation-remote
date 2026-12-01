"""Kernel-scheduled timer LED and the legacy software status indicator."""
import json
import logging
import threading
import time

class TimerLedController:
    def __init__(self, gpio, pin=23):
        self.gpio = gpio
        self.pin = pin
        self.available = False
        self.last_applied = None
        if pin <= 0:
            return
        try:
            gpio.setup(pin, gpio.OUT)
        except OSError:
            return
        try:
            gpio.output(pin, gpio.LOW)
        except OSError:
            gpio.close_output(pin)
            return
        self.available = True

    def sync(self, state, now=None):
        mode = state["state"]
        key = (mode, state["revision"])
        if not self.available or key == self.last_applied:
            return
        try:
            if mode == "RUNNING":
                deadline = state.get("deadline")
                if deadline is None:
                    seconds = state["remaining_seconds"]
                else:
                    now_val = time.monotonic() if now is None else now
                    seconds = deadline - now_val
                # 0은 취소 명령이므로 실행 중인 예약에는 최소 1ms를 보낸다.
                remaining_ms = max(1, round(seconds * 1000))
                self.gpio.set_timer_ms(self.pin, remaining_ms)
            elif mode in ("IDLE", "PAUSED"):
                self.gpio.clear_schedule(self.pin)
            # FINISHED에서는 그대로 둔다. 커널이 예약한 종료 점멸은 5초 뒤 꺼진다.
        except OSError as error:
            logging.warning("GPIO%d 타이머 예약을 비활성화합니다: %s", self.pin, error)
            self.close()
            return
        self.last_applied = key

    def read_status(self):
        if self.available:
            try:
                return self.gpio.get_status(self.pin)
            except (OSError, ValueError):
                pass
        return None

    @staticmethod
    def format_status(status):
        if status is None:
            return ""
        level = "ON" if status.level else "OFF"
        label = {"ARMED": "마감 예약 대기", "WARN": f"마감 1분 경고 점멸({level})",
                 "FINISH": f"종료 점멸({level})", "DONE": "종료 점멸 완료",
                 "MANUAL": f"대기({level})"}.get(status.mode_name)
        return f"적색 LED(GPIO{status.pin}): {label}" if label else ""

    def close(self):
        if self.available:
            self.available = False
            try:
                self.gpio.clear_schedule(self.pin)
            except OSError:
                pass
            finally:
                self.gpio.close_output(self.pin)


class StatusIndicator:
    def __init__(self, gpio, pin, timer, clock=time.monotonic, timer_notice=None):
        self.gpio, self.pin, self.timer, self.clock = gpio, pin, timer, clock
        self.timer_notice = timer_notice
        self.lock = threading.Lock()
        self.recording = False
        self.level = None
        self.last_status = None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.refresh()
        self.thread.start()

    def set_recording(self, active):
        with self.lock:
            self.recording = active
            self._refresh_locked()

    def _refresh_locked(self):
        state, now = self.timer.snapshot(), self.clock()
        level = self.recording
        if not level and state["state"] == "RUNNING" and state["remaining_seconds"] <= 60:
            level = int(now * 2) % 2 == 0
        if not level and state["state"] == "FINISHED" and now - state["finished_at"] < 5:
            level = int(now * 8) % 2 == 0
        if level != self.level:
            self.gpio.output(self.pin, self.gpio.HIGH if level else self.gpio.LOW)
            self.level = level
        status = (state["state"], state["remaining_seconds"], state["duration_seconds"])
        if status != self.last_status:
            if not getattr(self.timer, 'external_status', False):
                print("TimerStatus " + json.dumps(state), flush=True)
            self.last_status = status
        return state

    def refresh(self):
        with self.lock:
            return self._refresh_locked()

    def _run(self):
        while not self.stopped.is_set():
            try:
                events = self.timer.poll_events()
                state = self.refresh()
                for event in events:
                    print(f"TimerEvent {event}", flush=True)
                    if self.timer_notice is not None:
                        self.timer_notice(event, state)
            except (OSError, ValueError):
                logging.exception("타이머 표시 오류")
                return
            self.timer.wait(0.05)

    def close(self):
        self.stopped.set()
        self.timer.wake()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        with self.lock:
            self.gpio.output(self.pin, self.gpio.LOW)
