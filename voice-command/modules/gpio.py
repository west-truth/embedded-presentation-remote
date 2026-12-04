"""GPIO 출력 드라이버와 libgpiod v2의 버튼 에지 이벤트."""
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
import os
from queue import Empty
import sys

OUTPUT_DEVICE = "/dev/mygpio_output"
SET_PIN = ord("G") << 8
SET_TIMER_MS = SET_PIN | 1
RISING = "RISING"
FALLING = "FALLING"


def output_available():
    return sys.platform == "linux" and os.path.exists(OUTPUT_DEVICE)


@dataclass(frozen=True)
class GPIOStatus:
    pin: int
    level: int
    mode_name: str


@dataclass(frozen=True)
class GPIOEvent:
    pin: int
    edge: str
    timestamp_ns: int
    seqno: int


class GpioOutput:
    def __init__(self, pin):
        if not output_available():
            raise OSError(f"{OUTPUT_DEVICE} 장치가 없습니다.")
        import fcntl

        self.pin = pin
        self._ioctl = fcntl.ioctl
        self.fd = os.open(OUTPUT_DEVICE, os.O_RDWR)
        try:
            self._ioctl(self.fd, SET_PIN, pin)
            self.write(False)
        except OSError:
            self.close()
            raise

    def write(self, active):
        os.write(self.fd, b"1" if active else b"0")

    def set_timer_ms(self, remaining_ms):
        self._ioctl(self.fd, SET_TIMER_MS, max(0, int(remaining_ms)))

    def read(self):
        return int(os.read(self.fd, 1))

    def read_status(self):
        level, mode_name = os.read(self.fd, 32).decode().strip().split()
        return GPIOStatus(self.pin, int(level), mode_name)

    def close(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)


class ButtonEvents:
    """버튼 스레드가 직접 읽는 큐 인터페이스. 커널 시각과 에지 순서를 보존한다."""

    def __init__(self, pin=17, chip="/dev/gpiochip0"):
        if sys.platform != "linux" or not os.path.exists(chip):
            raise OSError(f"{chip} 장치가 없습니다.")
        try:
            import gpiod
            from gpiod.line import Bias, Clock, Direction, Edge
        except ImportError as error:
            raise OSError("버튼 입력에 libgpiod v2가 필요합니다.") from error

        self.pin = pin
        self.pending = deque()
        settings = gpiod.LineSettings(
            direction=Direction.INPUT, bias=Bias.PULL_DOWN, edge_detection=Edge.BOTH,
            debounce_period=timedelta(milliseconds=40), event_clock=Clock.MONOTONIC,
        )
        self.request = gpiod.request_lines(chip, consumer="voice-command", config={pin: settings})

    def get(self, timeout=None):
        if not self.pending:
            if not self.request.wait_edge_events(timeout=timeout):
                raise Empty
            self.pending.extend(self.request.read_edge_events())
        event = self.pending.popleft()
        edge = RISING if event.event_type == event.Type.RISING_EDGE else FALLING
        return GPIOEvent(self.pin, edge, event.timestamp_ns, event.line_seqno)

    def close(self):
        self.request.release()
