from datetime import timedelta
import fcntl
import os
import threading

import gpiod
from gpiod.line import Bias, Direction, Edge, Value

IN = 1
OUT = 0
LOW = 0
HIGH = 1

PUD_DOWN = Bias.PULL_DOWN
PUD_UP = Bias.PULL_UP
PUD_OFF = Bias.DISABLED
RISING = Edge.RISING
FALLING = Edge.FALLING
BOTH = Edge.BOTH

OUTPUT_DEVICE = "/dev/mygpio_output"
GPIO_CHIP = "/dev/gpiochip0"
SET_PIN = ord("G") << 8

output_fds = {}
input_requests = {}
input_biases = {}
event_threads = {}


def setup(pin, mode, pull_up_down=PUD_OFF):
    if mode == OUT:
        fd = os.open(OUTPUT_DEVICE, os.O_RDWR)
        try:
            fcntl.ioctl(fd, SET_PIN, pin)
        except OSError:
            os.close(fd)
            raise
        output_fds[pin] = fd
    elif mode == IN:
        settings = gpiod.LineSettings(direction=Direction.INPUT, bias=pull_up_down)
        input_requests[pin] = gpiod.request_lines(GPIO_CHIP, config={pin: settings})
        input_biases[pin] = pull_up_down
    else:
        raise ValueError("mode must be GPIO.IN or GPIO.OUT")


def input(pin):
    value = input_requests[pin].get_value(pin)
    return HIGH if value == Value.ACTIVE else LOW


def output(pin, value):
    os.write(output_fds[pin], b"1" if value == HIGH else b"0")


def read_output(pin):
    value = os.read(output_fds[pin], 1)
    if value not in (b"0", b"1"):
        raise RuntimeError("Use the voice remote GPIO driver with readback support")
    return int(value)


def _event_loop(pin, callback, stop_event):
    request = input_requests[pin]
    while not stop_event.is_set():
        if request.wait_edge_events(timeout=0.1):
            for event in request.read_edge_events():
                callback(pin)


def add_event_detect(pin, edge, callback, bouncetime=0):
    input_requests.pop(pin).release()
    settings = gpiod.LineSettings(
        direction=Direction.INPUT,
        bias=input_biases[pin],
        edge_detection=edge,
        debounce_period=timedelta(milliseconds=bouncetime),
    )
    input_requests[pin] = gpiod.request_lines(GPIO_CHIP, config={pin: settings})

    stop_event = threading.Event()
    thread = threading.Thread(
        target=_event_loop, args=(pin, callback, stop_event), daemon=True
    )
    event_threads[pin] = (stop_event, thread)
    thread.start()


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
