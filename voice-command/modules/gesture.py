"""GPIO 눌림·뗌 시각으로 클릭(NEXT), 더블클릭(PREVIOUS), 길게 누르기(PTT)를 구분한다."""
from queue import Empty
import time

from .gpio import FALLING, RISING

HOLD_NS = 250_000_000          # 0.25초 이상 누르면 길게 누르기(PTT)
DOUBLE_CLICK_NS = 220_000_000  # 뗀 뒤 0.22초 안에 다시 누르면 더블클릭


class GestureReader:
    def __init__(self, events, hold_ns=HOLD_NS, double_click_ns=DOUBLE_CLICK_NS):
        self.events = events
        self.hold_ns = hold_ns
        self.double_click_ns = double_click_ns
        self._pending = None  # 단일 클릭 직후 늦게 들어온 다음 눌림 이벤트 보관

    def _get(self, deadline_ns=None, stop_event=None):
        """deadline_ns까지 다음 GPIO 이벤트를 하나 꺼낸다. 시간 초과면 None."""
        if stop_event is not None and stop_event.is_set():
            return None
        if self._pending is not None:
            event = self._pending
            self._pending = None
            return event

        while stop_event is None or not stop_event.is_set():
            timeout = None
            if deadline_ns is not None:
                timeout = max(0.0, (deadline_ns - time.monotonic_ns()) / 1_000_000_000)
            if stop_event is not None:
                timeout = 0.1 if timeout is None else min(0.1, timeout)
            try:
                return self.events.get(timeout=timeout)
            except Empty:
                if deadline_ns is not None and time.monotonic_ns() >= deadline_ns:
                    return None
        return None

    def _wait_edge(self, direction, deadline_ns=None, stop_event=None):
        """원하는 방향(RISING 또는 FALLING)의 이벤트가 올 때까지 기다린다."""
        while True:
            event = self._get(deadline_ns, stop_event)
            if event is None:
                return None
            if event.edge == direction:
                return event

    def next_action(self, stop_event=None) -> str | None:
        """버튼 제스처 하나를 기다려 'NEXT', 'PREVIOUS', 'PTT_START' 중 하나를 반환한다."""
        while stop_event is None or not stop_event.is_set():
            # 1) 첫 번째 눌림(RISING) 대기
            down = self._wait_edge(RISING, stop_event=stop_event)
            if down is None:
                return None

            # 2) 0.25초 안에 떼는지 확인 -> 안 떼면 길게 누르기(PTT)
            up = self._wait_edge(FALLING, down.timestamp_ns + self.hold_ns, stop_event)
            if up is None:
                return None if (stop_event is not None and stop_event.is_set()) else "PTT_START"
            if up.timestamp_ns - down.timestamp_ns >= self.hold_ns:
                continue  # 큐에 밀려 있던 과거 홀드는 무시

            # 3) 뗀 뒤 0.22초 안에 두 번째 눌림이 오는지 확인 -> 안 오면 단일 클릭(NEXT)
            second = self._wait_edge(RISING, up.timestamp_ns + self.double_click_ns, stop_event)
            if second is None:
                return None if (stop_event is not None and stop_event.is_set()) else "NEXT"
            if second.timestamp_ns - up.timestamp_ns > self.double_click_ns:
                self._pending = second
                return "NEXT"

            # 4) 두 번째 눌림을 0.25초 안에 떼면 더블클릭(PREVIOUS), 계속 누르면 PTT
            up2 = self._wait_edge(FALLING, second.timestamp_ns + self.hold_ns, stop_event)
            if up2 is None:
                return None if (stop_event is not None and stop_event.is_set()) else "PTT_START"
            if up2.timestamp_ns - second.timestamp_ns < self.hold_ns:
                return "PREVIOUS"
        return None

    def check_released(self, timeout=0.0) -> bool:
        """PTT 녹음 중 버튼에서 손을 뗐는지 확인한다."""
        while True:
            try:
                event = self.events.get(timeout=timeout)
            except Empty:
                return False
            if event.edge == FALLING:
                return True
            timeout = 0.0

    def wait_release(self, stop_event=None):
        """녹음 시간 초과 후 버튼에서 손을 뗄 때까지 기다린다."""
        self._wait_edge(FALLING, stop_event=stop_event)
