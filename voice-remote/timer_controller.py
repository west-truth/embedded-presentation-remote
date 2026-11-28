"""팀원 PresentationTimer의 마감 시각·Condition 방식을 발표 리모컨에 연결한다."""
import math
import threading
import time


class PresentationTimer:
    def __init__(self, milestone_minutes=(3, 2, 1), idle_timeout_seconds=600, clock=time.monotonic):
        self.clock = clock
        self.condition = threading.Condition(threading.RLock())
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

    def snapshot(self):
        with self.condition:
            now = self.clock()
            self._advance(now)
            return {"state": self.state, "duration_seconds": self.duration,
                    "remaining_seconds": math.ceil(self.remaining),
                    "elapsed_seconds": max(0, int(self.duration - self.remaining)),
                    "finished_at": self.finished_at, "revision": self.revision}

    def apply(self, action, seconds=None, expected_revision=None):
        """Explicit, idempotent actions: repeating start never pauses a running timer."""
        with self.condition:
            now = self.clock()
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
            elif action in ("start_timer", "resume_timer"):
                if self.state == "RUNNING":
                    return self.snapshot()
                if self.state != "PAUSED" or self.remaining <= 0:
                    raise ValueError("먼저 발표 시간을 설정하세요.")
                self.deadline = now + self.remaining
                self.state = "RUNNING"
            elif action == "pause_timer":
                if self.state != "RUNNING":
                    return self.snapshot()
                self.deadline = None
                self.state = "PAUSED"
            elif action == "reset_timer":
                self._reset(now)
                self.events.clear()
                self.condition.notify_all()
                return self.snapshot()
            elif action == "timer_status":
                return self.snapshot()
            else:
                raise ValueError("지원하지 않는 타이머 동작입니다.")
            self.last_activity = now
            self.revision += 1
            self.condition.notify_all()
            return self.snapshot()

    def poll_events(self):
        with self.condition:
            self._advance(self.clock())
            events, self.events = self.events, []
            return events

    def wait(self, seconds):
        with self.condition:
            self.condition.wait(timeout=seconds)

    def wake(self):
        with self.condition:
            self.condition.notify_all()
