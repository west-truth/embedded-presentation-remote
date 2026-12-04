"""발표 타이머와 GPIO23의 커널 hrtimer 예약."""
import math
import threading
import time

from .gpio import GpioOutput


class PresentationTimer:
    STATE_IDLE = "IDLE"
    STATE_RUNNING = "RUNNING"
    STATE_PAUSED = "PAUSED"
    STATE_FINISHED = "FINISHED"

    def __init__(self, milestone_minutes=(3, 2, 1), idle_timeout_seconds=600, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.thresholds = sorted({int(m * 60) for m in milestone_minutes if m > 0}, reverse=True)
        self.idle_timeout = idle_timeout_seconds
        self.state = "IDLE"
        self.duration = 0
        self.remaining = 0.0
        self.deadline = None
        self.finished_at = None
        self.last_activity = clock()
        self.triggered = set()
        self.revision = 0
        self.events = []

    def _advance(self, now):
        if self.state == "RUNNING":
            self.remaining = max(0.0, self.deadline - now)
            if not self.remaining:
                self.finished_at = self.deadline
                self.last_activity = self.finished_at
                self.deadline = None
                self.state = "FINISHED"
                self.revision += 1
                self.events.append("FINISHED")
            else:
                for threshold in self.thresholds:
                    if self.remaining <= threshold and threshold not in self.triggered:
                        self.triggered.add(threshold)
                        self.events.append(f"MILESTONE_{threshold}")
        if (self.state in ("PAUSED", "FINISHED") and self.idle_timeout is not None
                and now - self.last_activity >= self.idle_timeout):
            self._reset(now)
            self.events.append("IDLE_RESET")

    def _reset(self, now):
        self.state, self.duration, self.remaining = "IDLE", 0, 0.0
        self.deadline = self.finished_at = None
        self.last_activity = now
        self.triggered.clear()
        self.revision += 1

    def snapshot(self, now=None):
        with self.lock:
            now = self.clock() if now is None else now
            self._advance(now)
            return {"state": self.state, "duration_seconds": self.duration,
                    "remaining_seconds": math.ceil(self.remaining),
                    "elapsed_seconds": max(0, int(self.duration - self.remaining)),
                    "deadline": self.deadline, "finished_at": self.finished_at, "revision": self.revision}

    def apply(self, action, seconds=None, expected_revision=None, now=None):
        """Explicit, idempotent actions: repeating start never pauses a running timer."""
        with self.lock:
            now = self.clock() if now is None else now
            self._advance(now)
            if expected_revision is not None and self.revision != expected_revision:
                raise ValueError("판단 중 타이머 상태가 바뀌었습니다. 다시 요청하세요.")
            if action in ("set_timer", "set_start_timer"):
                if type(seconds) is not int or not 1 <= seconds <= 7200:
                    raise ValueError("타이머는 1초~120분으로 설정하세요.")
                self.duration = seconds
                self.remaining = float(seconds)
                self.finished_at = None
                self.state = "RUNNING" if action == "set_start_timer" else "PAUSED"
                self.deadline = now + seconds if self.state == "RUNNING" else None
                self.triggered = {t for t in self.thresholds if t > seconds}
                self.events.clear()
            elif action == "start_timer":
                if self.state == "RUNNING":
                    return self.snapshot(now)
                if self.state != "PAUSED" or self.remaining <= 0:
                    raise ValueError("먼저 발표 시간을 설정하세요.")
                self.deadline = now + self.remaining
                self.state = "RUNNING"
            elif action == "pause_timer":
                if self.state != "RUNNING":
                    return self.snapshot(now)
                self.deadline = None
                self.state = "PAUSED"
            elif action == "reset_timer":
                self._reset(now)
                self.events.clear()                return self.snapshot(now)
            elif action == "timer_status":
                return self.snapshot(now)
            else:
                raise ValueError("지원하지 않는 타이머 동작입니다.")
            self.last_activity = now
            self.revision += 1            return self.snapshot(now)

    def poll_events(self, now=None):
        with self.lock:
            self._advance(self.clock() if now is None else now)
            events, self.events = self.events, []
            return events


class TimerLedController:
    def __init__(self, pin=23):
        self.output = None
        self.last_applied = None
        if pin > 0:
            try:
                self.output = GpioOutput(pin)
            except OSError:
                pass

    @property
    def available(self):
        return self.output is not None

    def sync(self, state, now=None):
        mode = state["state"]
        key = (mode, state["revision"])
        if not self.available or key == self.last_applied:
            return
        try:
            if mode == "RUNNING":
                now = time.monotonic() if now is None else now
                remaining_ms = max(1, round((state["deadline"] - now) * 1000))
                self.output.set_timer_ms(remaining_ms)
            elif mode in ("IDLE", "PAUSED"):
                self.output.set_timer_ms(0)
            # FINISHED: 커널이 종료 점멸을 5초간 마친 뒤 LED를 끈다.
        except OSError:
            self.close()
            return
        self.last_applied = key

    def read_status(self):
        if self.available:
            try:
                return self.output.read_status()
            except (OSError, ValueError):
                pass
        return None

    def close(self):
        if self.available:
            output, self.output = self.output, None
            try:
                output.set_timer_ms(0)
            except OSError:
                pass
            finally:
                output.close()
