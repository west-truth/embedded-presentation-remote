"""팀원 PresentationTimer의 마감 시각·Condition 방식을 발표 리모컨에 연결한다."""
import math
import threading
import time


class PresentationTimer:
    STATE_IDLE = "IDLE"
    STATE_RUNNING = "RUNNING"
    STATE_PAUSED = "PAUSED"
    STATE_FINISHED = "FINISHED"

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

    def snapshot(self, now=None):
        with self.condition:
            now = self.clock() if now is None else now
            self._advance(now)
            return {"state": self.state, "duration_seconds": self.duration,
                    "remaining_seconds": math.ceil(self.remaining),
                    "elapsed_seconds": max(0, int(self.duration - self.remaining)),
                    "deadline": self.deadline, "finished_at": self.finished_at, "revision": self.revision}

    def apply(self, action, seconds=None, expected_revision=None, now=None):
        """Explicit, idempotent actions: repeating start never pauses a running timer."""
        with self.condition:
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
            elif action in ("start_timer", "resume_timer"):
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
                self.events.clear()
                self.condition.notify_all()
                return self.snapshot(now)
            elif action == "timer_status":
                return self.snapshot(now)
            else:
                raise ValueError("지원하지 않는 타이머 동작입니다.")
            self.last_activity = now
            self.revision += 1
            self.condition.notify_all()
            return self.snapshot(now)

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

    # Team timer's public interface, backed by the same state as voice commands.
    def set_duration(self, minutes=0, seconds=0, now=None):
        total = (minutes or 0) * 60 + (seconds or 0)
        if isinstance(total, (int, float)) and not isinstance(total, bool) and float(total).is_integer():
            total = int(total)
        try:
            self.apply("set_timer", total, now=now)
        except ValueError as error:
            return False, str(error)
        return True, f"{total // 60}분 {total % 60}초 타이머가 설정되었습니다. 시작 명령으로 발표를 시작하세요."

    def start_or_resume(self, now=None):
        try:
            self.apply("start_timer", now=now)
        except ValueError as error:
            return False, str(error)
        return True, f"발표 타이머 시작/재개 ({self.format_status_message(now)})"

    def toggle(self, now=None):
        """Physical-button toggle; spoken 'start' remains idempotent."""
        with self.condition:
            state = self.snapshot(now)
            if state["state"] == self.STATE_RUNNING:
                self.pause(now)
                return True, f"발표 타이머 일시정지 ({self.format_status_message(now)})"
            return self.start_or_resume(now)

    def pause(self, now=None):
        with self.condition:
            if self.snapshot(now)["state"] != self.STATE_RUNNING:
                return False
            self.apply("pause_timer", now=now)
            return True

    def reset(self, now=None):
        self.apply("reset_timer", now=now)
        return "타이머와 상태가 초기화되었습니다."

    def touch_activity(self, now=None):
        with self.condition:
            self.last_activity = self.clock() if now is None else now
            self.condition.notify_all()

    def remaining_seconds(self, now=None):
        with self.condition:
            state = self.snapshot(now)
            return None if state["state"] == self.STATE_IDLE else self.remaining

    def format_status_message(self, now=None):
        state = self.snapshot(now)
        if state["state"] == self.STATE_IDLE:
            return "[남은 시각: 미설정] (타이머 대기 중)"
        minutes, seconds = divmod(state["remaining_seconds"], 60)
        label = {self.STATE_RUNNING: "진행 중", self.STATE_PAUSED: "발표 정지 중",
                 self.STATE_FINISHED: "시간 종료"}[state["state"]]
        return f"[남은 시각: {minutes}분 {seconds:02d}초] / ({label})"

    def format_remaining(self, now=None):
        return self.format_status_message(now)

    def wait_for_event(self, stop_event=None):
        """Team event-loop interface; wait until the next actual deadline."""
        with self.condition:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return [], True
                now = self.clock()
                events = self.poll_events()
                if events:
                    # Preserve the team script's MILESTONE_3M / MILESTONE_1M30S tags.
                    formatted = []
                    for event in events:
                        if event.startswith("MILESTONE_"):
                            minutes, seconds = divmod(int(event.split("_")[1]), 60)
                            event = f"MILESTONE_{minutes}M" + (f"{seconds}S" if seconds else "")
                        formatted.append(event)
                    return formatted, False
                deadlines = []
                if self.state == self.STATE_RUNNING:
                    deadlines = [self.deadline] + [self.deadline - t for t in self.thresholds
                                                   if t not in self.triggered and self.deadline - t > now]
                elif self.state in (self.STATE_PAUSED, self.STATE_FINISHED) and self.idle_timeout is not None:
                    deadlines = [self.last_activity + self.idle_timeout]
                timeout = max(0, min(deadlines) - now) if deadlines else None
                # stop_event alone is also observed; wake() avoids this bounded wait.
                if stop_event is not None:
                    timeout = min(timeout, .5) if timeout is not None else .5
                self.condition.wait(timeout)
