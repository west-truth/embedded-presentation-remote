from dataclasses import dataclass
from datetime import timedelta
import os
import queue
import threading

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import gpiod
    from gpiod.line import Bias, Edge
except ImportError:
    gpiod = None

IN = 1
OUT = 0
LOW = 0
HIGH = 1

if gpiod is not None:
    PUD_DOWN, PUD_UP, PUD_OFF = Bias.PULL_DOWN, Bias.PULL_UP, Bias.DISABLED
    RISING, FALLING, BOTH = Edge.RISING, Edge.FALLING, Edge.BOTH
else:
    PUD_DOWN, PUD_UP, PUD_OFF = "PULL_DOWN", "PULL_UP", "DISABLED"
    RISING, FALLING, BOTH = "RISING", "FALLING", "BOTH"

OUTPUT_DEVICE = "/dev/mygpio_output"
GPIO_CHIP = "/dev/gpiochip0"


# W10처럼 명령 번호와 정수 인자 하나만 커널에 보낸다.
MYGPIO_MAGIC = ord("G")
SET_PIN = (MYGPIO_MAGIC << 8) | 0
SET_TIMER_MS = (MYGPIO_MAGIC << 8) | 1


@dataclass(frozen=True)
class GPIOStatus:
    pin: int
    level: int
    mode_name: str


@dataclass(frozen=True)
class GPIOEvent:
    pin: int
    edge: object
    timestamp_ns: int
    seqno: int

output_fds = {}
input_requests = {}
input_biases = {}
event_threads = {}


def setup(pin, mode, pull_up_down=PUD_OFF):
    if mode == OUT:
        if fcntl is None:
            raise OSError("GPIO output requires Linux ioctl support")
        fd = os.open(OUTPUT_DEVICE, os.O_RDWR)
        try:
            fcntl.ioctl(fd, SET_PIN, pin)
        except OSError:
            os.close(fd)
            raise
        output_fds[pin] = fd
    elif mode == IN:
        if gpiod is None:
            raise OSError("GPIO input requires libgpiod v2")
        settings = gpiod.LineSettings(direction=gpiod.line.Direction.INPUT, bias=pull_up_down)
        input_requests[pin] = gpiod.request_lines(GPIO_CHIP, config={pin: settings})
        input_biases[pin] = pull_up_down
    else:
        raise ValueError("mode must be GPIO.IN or GPIO.OUT")


def input(pin):
    value = input_requests[pin].get_value(pin)
    return HIGH if value == gpiod.line.Value.ACTIVE else LOW


def output(pin, value):
    os.write(output_fds[pin], b"1" if value == HIGH else b"0")


def close_output(pin):
    fd = output_fds.pop(pin, None)
    if fd is not None:
        os.close(fd)


def read_output(pin):
    value = os.read(output_fds[pin], 1)
    if value not in (b"0", b"1"):
        raise RuntimeError("Use the voice remote GPIO driver with readback support")
    return int(value)


def set_timer_ms(pin, remaining_ms):
    fcntl.ioctl(output_fds[pin], SET_TIMER_MS, max(0, int(remaining_ms)))


def clear_schedule(pin):
    set_timer_ms(pin, 0)


def get_status(pin):
    level, mode_name = os.read(output_fds[pin], 32).decode().strip().split()
    return GPIOStatus(pin, int(level), mode_name)


def _event_loop(request, on_event, stop_event):
    while not stop_event.is_set():
        if request.wait_edge_events(timeout=0.1):
            for event in request.read_edge_events():
                on_event(event)


def _watch_edges(pin, edge, on_event, bouncetime):
    if pin in event_threads:
        stop_event, thread = event_threads.pop(pin)
        stop_event.set()
        thread.join()
    input_requests.pop(pin).release()
    settings = gpiod.LineSettings(
        direction=gpiod.line.Direction.INPUT,
        bias=input_biases[pin],
        edge_detection=edge,
        debounce_period=timedelta(milliseconds=bouncetime),
    )
    input_requests[pin] = gpiod.request_lines(GPIO_CHIP, config={pin: settings})

    stop_event = threading.Event()
    thread = threading.Thread(
        target=_event_loop, args=(input_requests[pin], on_event, stop_event), daemon=True
    )
    event_threads[pin] = (stop_event, thread)
    thread.start()


def add_event_detect(pin, edge, callback, bouncetime=0):
    _watch_edges(pin, edge, lambda event: callback(pin), bouncetime)


def open_event_queue(pin, edge=BOTH, bouncetime=40) -> queue.Queue:
    events = queue.Queue()

    def enqueue(event):
        direction = RISING if event.event_type == event.Type.RISING_EDGE else FALLING
        events.put(GPIOEvent(pin, direction, event.timestamp_ns, event.line_seqno))

    _watch_edges(pin, edge, enqueue, bouncetime)
    return events


def cleanup():
    for stop_event, thread in event_threads.values():
        stop_event.set()
        thread.join()
    for request in input_requests.values():
        request.release()
    for fd in output_fds.values():
        os.close(fd)
    input_requests.clear()
    output_fds.clear()
    input_biases.clear()
    event_threads.clear()
