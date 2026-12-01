"""One owner of GPIO18: recording overrides timer warnings. No network on this thread."""
import json
import logging
import threading
import time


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
