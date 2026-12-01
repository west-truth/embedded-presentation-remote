from datetime import timedelta
from pathlib import Path
import queue
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alsa_meter
from gesture import GestureReader
import mygpio as gpio


class GpioIoctlTests(unittest.TestCase):
    def setUp(self):
        self.ioctl = self.enterContext(patch.object(gpio, "fcntl", Mock())).ioctl
        self.enterContext(patch.dict(gpio.output_fds, {18: 91}))

    def test_ioctl_numbers(self):
        self.assertEqual(gpio.SET_PIN, 0x4700)
        self.assertEqual(gpio.SET_TIMER_MS, 0x4701)

    def test_timer_sends_only_remaining_ms(self):
        for value, expected in ((12.75, 12), (7_200_000, 7_200_000), (-4, 0)):
            with self.subTest(value=value):
                gpio.set_timer_ms(18, value)
                self.ioctl.assert_called_with(91, gpio.SET_TIMER_MS, expected)
        gpio.clear_schedule(18)
        self.ioctl.assert_called_with(91, gpio.SET_TIMER_MS, 0)

    def test_status_reads_a_fresh_line_each_time(self):
        read = self.enterContext(patch.object(gpio.os, "read"))
        for mode in ("MANUAL", "ARMED", "WARN", "FINISH", "DONE"):
            for level in (0, 1):
                with self.subTest(mode=mode, level=level):
                    read.return_value = f"{level} {mode}\n".encode()
                    self.assertEqual(gpio.get_status(18), gpio.GPIOStatus(18, level, mode))
                    read.assert_called_with(91, 32)
        self.ioctl.assert_not_called()


class GpioInterfaceTests(unittest.TestCase):
    def test_edges_callback_and_cleanup(self):
        gpiod = self.enterContext(patch.object(gpio, "gpiod", Mock()))
        original, watched, replacement = Mock(), Mock(), Mock()
        gpiod.request_lines.side_effect = [original, watched, replacement]
        types = SimpleNamespace(RISING_EDGE=1, FALLING_EDGE=2)
        events = [
            SimpleNamespace(Type=types, event_type=1, timestamp_ns=500, line_seqno=8),
            SimpleNamespace(Type=types, event_type=2, timestamp_ns=840, line_seqno=9),
        ]
        for req in (watched, replacement):
            batches = queue.Queue()
            batches.put(events)
            def wait(timeout, batches=batches, req=req):
                try:
                    req.read_edge_events.return_value = batches.get(timeout=timeout)
                except queue.Empty:
                    return False
                return True
            req.wait_edge_events.side_effect = wait

        self.addCleanup(gpio.cleanup)
        gpio.setup(17, gpio.IN, gpio.PUD_DOWN)
        original.get_value.return_value = gpiod.line.Value.ACTIVE
        self.assertEqual(gpio.input(17), gpio.HIGH)
        original.get_value.return_value = gpiod.line.Value.INACTIVE
        self.assertEqual(gpio.input(17), gpio.LOW)
        q = gpio.open_event_queue(17)
        gpiod.LineSettings.assert_called_with(direction=gpiod.line.Direction.INPUT,
                                             bias=gpio.PUD_DOWN, edge_detection=gpio.BOTH,
                                             debounce_period=timedelta(milliseconds=40))
        self.assertEqual(q.get(timeout=2), gpio.GPIOEvent(17, gpio.RISING, 500, 8))
        self.assertEqual(q.get(timeout=2), gpio.GPIOEvent(17, gpio.FALLING, 840, 9))
        original.release.assert_called_once()
        _, first_thread = gpio.event_threads[17]
        self.assertTrue(first_thread.daemon)
        seen = queue.Queue()
        gpio.add_event_detect(17, gpio.RISING, seen.put)
        self.assertFalse(first_thread.is_alive())
        watched.release.assert_called_once()
        self.assertEqual([seen.get(timeout=2), seen.get(timeout=2)], [17, 17])
        _, callback_thread = gpio.event_threads[17]
        gpio.cleanup()
        self.assertFalse(callback_thread.is_alive())
        replacement.release.assert_called_once()
        self.assertFalse(gpio.event_threads)
        self.assertFalse(gpio.input_requests)

    def test_legacy_output_and_readback(self):
        driver = self.enterContext(patch.object(gpio, "fcntl", Mock()))
        os_api = self.enterContext(patch.object(gpio, "os", Mock()))
        os_api.open.return_value = 91
        os_api.read.side_effect = [b"1", b"0", b""]
        self.addCleanup(gpio.cleanup)
        gpio.setup(18, gpio.OUT)
        driver.ioctl.assert_called_once_with(91, 0x4700, 18)
        for level in (gpio.HIGH, gpio.LOW):
            gpio.output(18, level)
            self.assertEqual(gpio.read_output(18), level)
        self.assertEqual(os_api.write.call_args_list, [call(91, b"1"), call(91, b"0")])
        with self.assertRaises(RuntimeError):
            gpio.read_output(18)
        gpio.cleanup()
        os_api.close.assert_called_once_with(91)


def edge(direction, t):
    return gpio.GPIOEvent(17, direction, t, 1)


class GestureTests(unittest.TestCase):
    def setUp(self):
        self.q = queue.Queue()
        self.reader = GestureReader(self.q)
        self.down = 1_000_000_000
        self.up = self.down + 50_000_000

    def push(self, *pairs):
        for direction, t in pairs:
            self.q.put(edge(direction, t))

    def test_single_click(self):
        self.push((gpio.RISING, self.down), (gpio.FALLING, self.up))
        with patch("gesture.time.monotonic_ns", return_value=self.up + 220_000_000):
            self.assertEqual(self.reader.next_action(), "NEXT")

    def test_double_click_at_inclusive_boundary(self):
        second = self.up + 220_000_000
        self.push((gpio.RISING, self.down), (gpio.FALLING, self.up),
                  (gpio.RISING, second), (gpio.FALLING, second + 1))
        with patch("gesture.time.monotonic_ns", return_value=second + 10):
            self.assertEqual(self.reader.next_action(), "PREVIOUS")

    def test_late_second_press_starts_independent_click(self):
        second = self.up + 220_000_001
        self.push((gpio.RISING, self.down), (gpio.FALLING, self.up),
                  (gpio.RISING, second), (gpio.FALLING, second + 1))
        with patch("gesture.time.monotonic_ns", return_value=second + 220_000_001):
            self.assertEqual(self.reader.next_action(), "NEXT")
            self.assertEqual(self.reader.next_action(), "NEXT")

    def test_hold_and_release(self):
        self.push((gpio.RISING, self.down))
        with patch("gesture.time.monotonic_ns", return_value=self.down + 250_000_000):
            self.assertEqual(self.reader.next_action(), "PTT_START")
        self.assertFalse(self.reader.check_released(0))
        self.push((gpio.FALLING, self.down + 600_000_000))
        self.assertTrue(self.reader.check_released(0))

    def test_tap_followed_by_hold(self):
        second = self.up + 50_000_000
        self.push((gpio.RISING, self.down), (gpio.FALLING, self.up), (gpio.RISING, second))
        with patch("gesture.time.monotonic_ns", return_value=second + 250_000_000):
            self.assertEqual(self.reader.next_action(), "PTT_START")

    def test_buffered_400ms_press_is_silent_then_next_tap_decodes(self):
        self.push((gpio.RISING, 0), (gpio.FALLING, 400_000_000),
                  (gpio.RISING, self.down), (gpio.FALLING, self.up))
        with patch("gesture.time.monotonic_ns", return_value=2_000_000_000):
            self.assertEqual(self.reader.next_action(), "NEXT")
        self.assertTrue(self.q.empty())

    def test_stop_interrupts_idle_wait(self):
        stop = threading.Event()
        def stop_while_waiting(timeout):
            self.assertLessEqual(timeout, 0.1)
            stop.set()
            raise queue.Empty
        q = Mock()
        q.get.side_effect = stop_while_waiting
        self.assertIsNone(GestureReader(q).next_action(stop))


class AlsaTests(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(alsa_meter.subprocess, "run"))
        self.run.return_value = Mock(returncode=0, stdout=(
            "; type=INTEGER,access=r----,values=8,min=0\n"
            "  : values=7,48000,50,16,3,16384,11,48000\n"))

    def test_parse_alsa_target(self):
        for pcm, expected in (
            ("plughw:CARD=Device,DEV=0", ("Device", 0)), ("hw:Device,0", ("Device", 0)),
            ("hw:2,3,1", ("2", 3)), ("hw:Device", ("Device", 0)),
            ("plughw:DEV=4,CARD=USB", ("USB", 4)), ("default", ("default", 0)),
        ):
            with self.subTest(pcm=pcm):
                self.assertEqual(alsa_meter.parse_alsa_target(pcm), expected)

    def test_commands_values_and_close(self):
        get = ["amixer", "-c", "Device", "cget", "iface=PCM,name=Mic Stream Stats,device=4"]
        set_threshold = ["amixer", "-c", "Device", "cset", "iface=PCM,name=Mic Energy Threshold,device=4", "99"]
        with alsa_meter.AlsaStreamMeter("plughw:Device,4") as meter:
            self.assertTrue(meter.available)
            self.run.assert_called_once()
            self.assertEqual(self.run.call_args.args[0], get)
            stats = meter.read_stats()
            self.assertEqual(self.run.call_args.args[0], get)
            self.assertEqual(stats, alsa_meter.MicStreamStats(7, 48000, 50, 16, 3, 16384, 11, 48000))
            self.assertTrue(stats.supported)
            self.assertEqual(stats.peak_percent, 50.0)
            self.assertTrue(meter.set_energy_threshold(99))
            self.assertEqual(self.run.call_args.args[0], set_threshold)
            self.run.return_value.returncode = 1
            self.assertFalse(meter.set_energy_threshold(99))
        self.run.reset_mock()
        meter.close()
        self.assertFalse(meter.available)
        self.assertIsNone(meter.read_stats())
        self.assertFalse(meter.set_energy_threshold(99))
        self.run.assert_not_called()

    def test_default_card_and_idle_stream(self):
        self.run.return_value.stdout = "  : values=0,0,0,0,0,0,0,0"
        with alsa_meter.AlsaStreamMeter("default") as meter:
            self.assertTrue(meter.available)
            self.assertFalse(meter.read_stats().supported)
        self.assertEqual(self.run.call_args.args[0], ["amixer", "cget", "iface=PCM,name=Mic Stream Stats,device=0"])

    def test_missing_amixer_or_control(self):
        for error in (FileNotFoundError(), None):
            with self.subTest(error=error):
                self.run.side_effect = error
                self.run.return_value.returncode = 1
                with alsa_meter.AlsaStreamMeter() as meter:
                    self.assertFalse(meter.available)
                    self.assertIsNone(meter.read_stats())
                    self.assertFalse(meter.set_energy_threshold(10))

    def test_disconnected_or_malformed_read(self):
        for code, output in ((1, ""), (0, ""), (0, ": values=1,2"), (0, ": values=1,2,3,4,5,6,7,x")):
            with self.subTest(code=code, output=output):
                self.run.side_effect = [self.run.return_value, Mock(returncode=code, stdout=output)]
                with alsa_meter.AlsaStreamMeter() as meter:
                    self.assertTrue(meter.available)
                    self.assertIsNone(meter.read_stats())
                    self.assertFalse(meter.available)
