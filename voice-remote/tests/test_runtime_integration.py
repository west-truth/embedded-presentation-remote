"""Exercise the runtime with real gesture decoding, worker threads and timer state."""
from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
import errno
import io
import json
from pathlib import Path
from queue import Queue
import socketserver
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mic_check
import mygpio as gpio
import voice_remote as remote
from alsa_meter import MicStreamStats
from status_indicator import TimerLedController
from timer_bridge import TimerBridge, TimerProxy
from timer_controller import PresentationTimer
from voice_tools import Command, VoiceTools


class EndSession(Exception):
    pass


class ButtonEvents(Queue):
    """Supply the next user interaction when the gesture loop waits for a press."""
    def get(self, block=True, timeout=None):
        if timeout is None and self.empty():
            try:
                step = next(self.interactions)
            except StopIteration:
                raise EndSession from None
            step()
        return super().get(block, timeout)

    def edges(self, *directions):
        # Already timestamped by the kernel. No sleeping to encode clicks/holds.
        start = time.monotonic_ns() - 1_000_000_000
        for i, direction in enumerate(directions):
            self.put(gpio.GPIOEvent(17, direction, start + i * 50_000_000, i))

    def hold(self):
        self.edges(gpio.RISING)

    def release(self):
        self.edges(gpio.FALLING)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.events = ButtonEvents()
        self.gpio = self.enterContext(patch.object(remote, "GPIO", Mock(wraps=gpio)))
        self.gpio.HIGH, self.gpio.LOW = gpio.HIGH, gpio.LOW
        self.gpio.setup = Mock()
        self.gpio.cleanup = Mock()
        self.gpio.open_event_queue = Mock(return_value=self.events)
        self.gpio.read_output = Mock(return_value=1)
        self.gpio.output = Mock(side_effect=lambda pin, level: self.events.release() if level else None)
        self.keyboard = Mock()
        self.keyboard.send_command.return_value = True
        self.enterContext(patch.dict(sys.modules, keyboard=SimpleNamespace(
            VirtualKeyboard=lambda: nullcontext(self.keyboard))))
        self.stats = MicStreamStats(2, 2400, 5, 2, 0, 16384, 0, 48000)
        self.meter = Mock(available=True)
        self.meter.read_stats.side_effect = self.read_stats
        self.enterContext(patch.object(remote, "AlsaStreamMeter", return_value=nullcontext(self.meter)))
        self.mic = Mock()
        self.mic.poll.return_value = None
        self.paths = []
        self.start = self.enterContext(patch.object(remote, "start_recording", side_effect=self.start_capture))
        self.stop = self.enterContext(patch.object(remote, "stop_recording", return_value=0))
        self.model = Mock()
        self.timer = PresentationTimer()
        self.timer.external_status = True
        self.tools = VoiceTools(Mock(), self.timer, SimpleNamespace(calls=[]))
        self.tools.decide = Mock(return_value=None)
        self.args = SimpleNamespace(voice_tools=self.tools, alsa_device="hw:Device,0")
        self.log = self.enterContext(redirect_stdout(io.StringIO()))

    def read_stats(self):
        return self.stats if self.paths else replace(self.stats, capture_seq=1)

    def start_capture(self, path, device):
        self.assertEqual(device, self.args.alsa_device)
        self.paths.append(path)
        path.write_bytes(b"\x01\x20" * 2400)
        return self.mic

    def run_interactions(self, *steps):
        self.events.interactions = iter(steps)
        with self.assertRaises(EndSession):
            remote.run_remote(self.args, self.model)
        self.gpio.open_event_queue.assert_called_once_with(17, self.gpio.BOTH, bouncetime=40)

    def click_during_decision(self, command):
        deciding, resume = threading.Event(), threading.Event()

        def decide(_wav):
            deciding.set()
            if not resume.wait(3):
                raise TimeoutError("Did not receive button clicks during decision")
            return command

        self.tools.decide.side_effect = decide

        def click():
            self.assertTrue(deciding.wait(2))
            self.events.edges(gpio.RISING, gpio.FALLING)

        def double_click():
            self.keyboard.send_command.assert_called_once_with("NEXT")
            self.events.edges(gpio.RISING, gpio.FALLING, gpio.RISING, gpio.FALLING)

        def finish():
            try:
                self.assertEqual(self.keyboard.send_command.call_args_list, [call("NEXT"), call("PREVIOUS")])
            finally:
                resume.set()
            raise EndSession

        self.run_interactions(self.events.hold, click, double_click, finish)
        self.assertEqual(self.keyboard.send_command.call_args_list, [call("NEXT"), call("PREVIOUS")])
        self.assertIn("Button NEXT keys sent", self.log.getvalue())
        self.assertIn("Button PREVIOUS keys sent", self.log.getvalue())
        self.gpio.setup.assert_has_calls([call(18, self.gpio.OUT), call(17, self.gpio.IN, pull_up_down=self.gpio.PUD_DOWN)])
        self.assertEqual(self.gpio.setup.call_count, 2)  # GUI owns the red LED.

    def test_clicks_cancel_blocked_voice_page_even_after_return_to_same_page(self):
        self.tools.presentation.visible_page.return_value = 2
        self.tools.presentation.slides = {12: "Demo"}
        self.click_during_decision(Command("go_to_page", 12, page_before=2))
        self.assertIn(remote.STALE_MESSAGE, self.log.getvalue())
        self.tools.presentation.visible_page.assert_not_called()

    def test_clicks_preserve_blocked_timer_command(self):
        self.timer.apply("set_start_timer", 120)
        self.click_during_decision(Command("pause_timer"))
        self.assertEqual(self.timer.snapshot()["state"], "PAUSED")
        self.assertNotIn(remote.STALE_MESSAGE, self.log.getvalue())

    def test_page_check_and_key_dispatch_share_button_lock(self):
        self.tools.decide.return_value = Command("next_slide", page_before=2)
        self.tools.presentation.visible_page.return_value = 2

        def assert_locked():
            if remote.keyboard_lock.acquire(blocking=False):
                remote.keyboard_lock.release()
                self.fail("버튼 스레드가 페이지 검사와 전송 사이에 키를 보낼 수 있음")

        def is_stale():
            assert_locked()
            return False

        def send(command):
            assert_locked()
            return True

        self.keyboard.send_command.side_effect = send
        with patch.object(remote, "pcm_to_wave"):
            remote.process_audio(Path("capture.pcm"), self.args, self.model, self.keyboard, 0,
                                 is_stale=is_stale)
        self.keyboard.send_command.assert_called_once_with("NEXT")

    def test_stale_local_recognition_sends_no_keys(self):
        self.args.voice_tools = None
        self.model.recognize.return_value = "twelve"
        with patch.object(remote, "get_command", return_value=12), patch.object(remote, "pcm_to_wave"):
            remote.process_audio(Path("capture.pcm"), self.args, self.model, self.keyboard, 0,
                                 is_stale=lambda: True)
        self.keyboard.send_command.assert_not_called()
        self.assertIn(remote.STALE_MESSAGE, self.log.getvalue())

    def test_first_pcm_lights_led_and_final_stats_warn_for_clipping(self):
        self.stats = replace(self.stats, clip_windows=3)
        self.gpio.read_output.side_effect = OSError("readback unavailable")

        def read():
            if self.paths:
                self.stop.assert_called_once_with(self.mic, 0.2)
            return self.read_stats()

        def output(pin, level):
            if level:
                self.assertEqual(self.meter.read_stats.call_count, 1)
                self.assertGreater(self.paths[0].stat().st_size, 0)
                self.events.release()

        self.meter.read_stats.side_effect = read
        self.gpio.output.side_effect = output
        with patch.object(remote, "wait_for_capture", wraps=remote.wait_for_capture) as wait:
            self.run_interactions(self.events.hold)
        wait.assert_called_once_with(self.mic, self.paths[0])
        self.assertEqual(self.meter.read_stats.call_count, 2)
        self.stop.assert_called_once_with(self.mic, 0.2)
        self.tools.decide.assert_called_once_with(self.paths[0].with_suffix(".wav"))
        lines = self.log.getvalue().splitlines()
        self.assertIn("Recording started. LED=unknown", lines)
        stats = json.loads(next(line.removeprefix("MicStats ") for line in lines if line.startswith("MicStats ")))
        self.assertEqual(stats, dict(seq=2, frames=2400, windows=5, active_windows=2,
                                     clip_windows=3, peak_pct=50.0, rate=48000))
        self.assertIn("MicWarning 입력 포화 감지 (3/5 구간)", self.log.getvalue())

    def test_no_active_windows_skips_voice_tools(self):
        self.stats = replace(self.stats, active_windows=0)
        self.run_interactions(self.events.hold)
        self.tools.decide.assert_not_called()
        self.assertIn("기준 에너지를 넘은 발화 구간 없음", self.log.getvalue())

    def test_zero_final_frames_skips_local_stt(self):
        self.args.voice_tools = None
        self.meter.read_stats.side_effect = [replace(self.stats, capture_seq=1),
                                            replace(self.stats, pcm_frames=0)]
        self.run_interactions(self.events.hold)
        self.model.recognize.assert_not_called()
        self.assertIn("마이크 입력 없음", self.log.getvalue())

    def test_release_before_first_packet_keeps_green_led_off(self):
        def release_on_open(path, device):
            self.events.release()
            return self.start_capture(path, device)
        self.start.side_effect = release_on_open
        self.run_interactions(self.events.hold)
        self.assertNotIn(call(18, 1), self.gpio.output.call_args_list)
        self.assertEqual(self.meter.read_stats.call_count, 2)  # Baseline and final stats only.
        self.tools.decide.assert_not_called()

    def test_release_during_first_pcm_wait_keeps_green_led_off(self):
        def release_during_wait(mic, path):
            self.events.release()
            self.events.edges(gpio.RISING, gpio.FALLING)
            return True

        with patch.object(remote, "wait_for_capture", side_effect=release_during_wait):
            self.run_interactions(self.events.hold)
        self.assertNotIn(call(18, 1), self.gpio.output.call_args_list)
        self.tools.decide.assert_not_called()
        self.keyboard.send_command.assert_called_once_with("NEXT")

    def test_old_stats_do_not_block_new_audio(self):
        old = replace(self.stats, capture_seq=1, active_windows=0, clip_windows=3)
        self.meter.read_stats.side_effect = [old, old]
        self.run_interactions(self.events.hold)
        self.tools.decide.assert_called_once()
        self.assertNotIn("MicStats", self.log.getvalue())
        self.assertNotIn("MicWarning", self.log.getvalue())

    def test_buffered_400ms_hold_never_opens_mic(self):
        def delayed_hold():
            start = time.monotonic_ns() - 1_000_000_000
            self.events.put(gpio.GPIOEvent(17, gpio.RISING, start, 1))
            self.events.put(gpio.GPIOEvent(17, gpio.FALLING, start + 400_000_000, 2))

        self.run_interactions(delayed_hold, lambda: self.events.edges(gpio.RISING, gpio.FALLING))
        self.start.assert_not_called()
        self.keyboard.send_command.assert_called_once_with("NEXT")

    def test_capture_limit_stops_before_waiting_for_release(self):
        self.mic.poll.side_effect = [None, 0]
        self.gpio.output.side_effect = None
        def let_go():
            self.stop.assert_called_once_with(self.mic, 0)
            self.assertEqual(self.gpio.output.call_args, call(18, 0))
            self.events.release()
        self.run_interactions(self.events.hold, let_go)
        self.assertIn("녹음 시간 초과", self.log.getvalue())
        self.tools.decide.assert_not_called()
        self.keyboard.send_command.assert_not_called()

    def test_readiness_timeout_consumes_release_and_keeps_next_click(self):
        def let_go():
            self.assertNotIn(call(18, 1), self.gpio.output.call_args_list)
            self.stop.assert_called_once_with(self.mic, 0)
            self.events.release()

        with patch.object(remote, "wait_for_capture", return_value=False):
            self.run_interactions(self.events.hold, let_go, lambda: self.events.edges(gpio.RISING, gpio.FALLING))
        self.keyboard.send_command.assert_called_once_with("NEXT")
        self.tools.decide.assert_not_called()

    def test_file_fallback_queues_distinct_recordings_in_order(self):
        self.meter.available = False
        self.meter.read_stats.side_effect = None
        self.meter.read_stats.return_value = None
        self.run_interactions(self.events.hold, self.events.hold)
        self.meter.read_stats.assert_not_called()
        self.assertEqual([path.name for path in self.paths], ["utterance-1.pcm", "utterance-2.pcm"])
        self.assertEqual(self.tools.decide.call_args_list, [call(path.with_suffix(".wav")) for path in self.paths])

    def test_standalone_poller_drives_red_pin(self):
        self.timer.external_status = False
        self.gpio.close_output = Mock()
        scheduled = threading.Event()
        self.gpio.set_timer_ms = Mock(side_effect=lambda pin, ms: scheduled.set())
        self.gpio.clear_schedule = Mock()
        self.timer.clock = lambda: 100
        self.enterContext(patch("status_indicator.time", Mock(monotonic=self.timer.clock)))
        self.enterContext(patch.object(remote, "standalone_overlay", return_value=nullcontext(None)))

        def start_timer():
            self.timer.apply("set_start_timer", 120)
            self.assertTrue(scheduled.wait(2))
            self.gpio.set_timer_ms.assert_called_once_with(23, 120000)
            raise EndSession

        self.run_interactions(start_timer)
        self.gpio.close_output.assert_called_once_with(23)


class TimerLedTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(socketserver, "ThreadingUnixStreamServer"), "Pi Unix socket test")
    def test_socket_preserves_fractional_deadline_for_led_owner(self):
        now = 123.456789
        timer = PresentationTimer(clock=lambda: now)
        bridge = TimerBridge(timer)
        self.addCleanup(bridge.close)
        voice = TimerProxy(bridge.path)
        voice.apply("set_start_timer", seconds=80)
        now += 0.75
        pins = Mock()
        led = TimerLedController(pins)
        self.addCleanup(led.close)
        led.sync(voice.snapshot(), now=now)
        pins.set_timer_ms.assert_called_once_with(23, 79250)

    def test_fractional_deadline_deduplication_pause_reset_and_finish(self):
        now = 100.125
        timer = PresentationTimer(clock=lambda: now)
        pins = Mock(LOW=0)
        led = TimerLedController(pins)
        pins.output.assert_called_once_with(23, 0)
        running = timer.apply("set_start_timer", 90)
        now += 0.4
        led.sync(timer.snapshot(), now=now)
        led.sync(timer.snapshot(now + 0.9), now=now + 0.9)
        pins.set_timer_ms.assert_called_once_with(23, 89600)
        self.assertEqual(running["deadline"], 190.125)
        led.sync(timer.apply("pause_timer"))
        led.sync(timer.snapshot())
        led.sync(timer.apply("reset_timer"))
        self.assertEqual(pins.clear_schedule.call_args_list, [call(23), call(23)])
        led.sync(timer.apply("set_start_timer", 1), now=now)
        now += 1
        led.sync(timer.snapshot())
        self.assertEqual(timer.state, "FINISHED")
        self.assertEqual(pins.set_timer_ms.call_args_list, [call(23, 89600), call(23, 1000)])
        self.assertEqual(pins.clear_schedule.call_count, 2)
        led.close()
        led.close()
        self.assertEqual(pins.clear_schedule.call_count, 3)
        pins.close_output.assert_called_once_with(23)
        pins.cleanup.assert_not_called()

    def test_late_running_snapshot_uses_one_ms_and_finished_alone_stays_low(self):
        pins = Mock(LOW=0)
        led = TimerLedController(pins)
        self.addCleanup(led.close)
        led.sync({"state": "FINISHED", "revision": 1})
        pins.set_timer_ms.assert_not_called()
        pins.output.assert_called_once_with(23, 0)
        led.sync({"state": "RUNNING", "revision": 2, "deadline": 5}, now=6)
        pins.set_timer_ms.assert_called_once_with(23, 1)

    def test_unavailable_pin_and_old_driver_release_only_owned_pin(self):
        for pin in (0, 23):
            with self.subTest(pin=pin):
                pins = Mock()
                pins.setup.side_effect = OSError(errno.EBUSY, "busy")
                led = TimerLedController(pins, pin)
                led.close()
                self.assertFalse(led.available)
                self.assertIsNone(led.read_status())
                self.assertEqual(pins.setup.call_count, int(pin > 0))
                pins.close_output.assert_not_called()
        pins = Mock()
        pins.set_timer_ms.side_effect = OSError(errno.ENOTTY, "old driver")
        led = TimerLedController(pins)
        with self.assertLogs(level="WARNING"):
            led.sync({"state": "RUNNING", "revision": 1, "remaining_seconds": 4}, now=5)
        pins.set_timer_ms.assert_called_once_with(23, 4000)
        pins.close_output.assert_called_once_with(23)
        self.assertFalse(led.available)

    def test_status_from_driver_formats_all_modes(self):
        pins = Mock()
        led = TimerLedController(pins)
        for mode, label in (("MANUAL", "대기(ON)"), ("ARMED", "마감 예약 대기"),
                            ("WARN", "마감 1분 경고 점멸(ON)"), ("FINISH", "종료 점멸(ON)"),
                            ("DONE", "종료 점멸 완료")):
            pins.get_status.return_value = gpio.GPIOStatus(23, 1, mode)
            self.assertEqual(led.format_status(led.read_status()), f"적색 LED(GPIO23): {label}")
            pins.get_status.assert_called_with(23)
        pins.get_status.side_effect = OSError()
        self.assertEqual(led.format_status(led.read_status()), "")


class CalibrationTests(unittest.TestCase):
    def test_accepted_calibration_sets_kernel_mean_square_threshold(self):
        for noise_dbfs, threshold in ((-80, 10737), (-40, 852903), (0, 1 << 30)):
            with self.subTest(noise_dbfs=noise_dbfs):
                levels = mic_check.SpeechLevels(noise_dbfs, 2, -6)
                meter = Mock(available=True)
                with (patch.object(mic_check, "measure", return_value=levels),
                      patch.object(mic_check, "AlsaStreamMeter", return_value=nullcontext(meter)) as open_meter,
                      patch.object(mic_check, "mixer") as mixer, redirect_stdout(io.StringIO()) as log):
                    mic_check.calibrate(0, 0)
                open_meter.assert_called_once_with(f"hw:{mic_check.CARD},0")
                mixer.assert_not_called()
                meter.set_energy_threshold.assert_called_once_with(threshold)
                self.assertIn(f"커널 발화 에너지 기준 적용 · {threshold}", log.getvalue())
