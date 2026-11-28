import contextlib
import io
import math
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from timer_controller import PresentationTimer
from status_indicator import StatusIndicator


class TimerTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.timer = PresentationTimer(clock=lambda: self.now, idle_timeout_seconds=30)

    def test_configure_pause_resume_and_repeated_start(self):
        configured = self.timer.apply('set_timer', 200)
        self.assertEqual((configured['state'], configured['remaining_seconds']), ('PAUSED', 200))
        self.now = 5
        running = self.timer.apply('start_timer')
        self.now = 15.25
        repeated = self.timer.apply('start_timer')
        self.assertEqual(repeated['revision'], running['revision'])
        self.assertEqual(repeated['remaining_seconds'], 190)
        self.assertEqual(repeated['state'], 'RUNNING')
        self.timer.apply('pause_timer')
        self.now = 25
        paused = self.timer.snapshot()
        self.assertEqual((paused['state'], paused['remaining_seconds']), ('PAUSED', 190))
        self.timer.apply('resume_timer')
        self.now = 35
        self.assertEqual(self.timer.snapshot()['remaining_seconds'], 180)

    def test_milestones_finish_and_idle_reset_emit_once(self):
        self.timer.apply('set_start_timer', 181)
        checkpoints = ((1, 'MILESTONE_180'), (61, 'MILESTONE_120'),
                       (121, 'MILESTONE_60'), (181, 'FINISHED'), (211, 'IDLE_RESET'))
        for timestamp, event in checkpoints:
            with self.subTest(event=event):
                self.now = timestamp
                self.assertEqual(self.timer.poll_events(), [event])
                self.assertEqual(self.timer.poll_events(), [])
        self.assertEqual(self.timer.snapshot()['state'], 'IDLE')

    def test_paused_timer_auto_reset_and_reset_revision_guard(self):
        revision = self.timer.apply('set_timer', 10)['revision']
        self.now = 30
        with self.assertRaises(ValueError):
            self.timer.apply('start_timer', expected_revision=revision)
        self.assertEqual(self.timer.poll_events(), ['IDLE_RESET'])
        self.assertEqual(self.timer.snapshot()['duration_seconds'], 0)

    def test_rejects_invalid_duration_without_state_change(self):
        for value in (None, 0, -1, 7201, True, 10.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.timer.apply('set_start_timer', value)
        self.assertEqual(self.timer.snapshot()['state'], 'IDLE')
        self.assertEqual(self.timer.snapshot()['revision'], 0)

    def test_team_api_short_timer_and_explicit_button_toggle(self):
        self.assertTrue(self.timer.set_duration(seconds=30)[0])
        self.assertTrue(self.timer.start_or_resume()[0])
        self.assertEqual(self.timer.poll_events(), [])
        self.timer.start_or_resume()
        self.assertEqual(self.timer.state, 'RUNNING')
        self.timer.toggle()
        self.assertEqual(self.timer.state, 'PAUSED')
        self.timer.toggle()
        self.now = 30
        self.assertEqual(self.timer.wait_for_event(), (['FINISHED'], False))
        self.assertEqual(self.timer.state, 'FINISHED')

    def test_long_run_pause_and_finish_get_fresh_idle_deadline(self):
        timer = PresentationTimer(clock=lambda: self.now, idle_timeout_seconds=600)
        timer.set_duration(minutes=12)
        timer.start_or_resume()
        self.now = 660
        timer.pause()
        self.assertEqual(timer.snapshot()['state'], 'PAUSED')
        self.now = 661
        timer.start_or_resume()
        self.now = 721
        self.assertEqual(timer.snapshot()['state'], 'FINISHED')
        self.assertEqual(timer.snapshot()['remaining_seconds'], 0)
        self.now = 1320
        self.assertEqual(timer.snapshot()['state'], 'FINISHED')
        self.now = 1321
        self.assertEqual(timer.snapshot()['state'], 'IDLE')


class TimerIndicatorTests(unittest.TestCase):
    def test_timer_finishes_during_blocked_decision_and_recording_has_priority(self):
        finished = threading.Event()

        class TimerOutput(io.StringIO):
            def write(self, value):
                written = super().write(value)
                if value == 'TimerEvent FINISHED':
                    finished.set()
                return written

        timer = PresentationTimer()
        gpio = Mock(HIGH=1, LOW=0)
        # Select the dark blink phase before and after the countdown expires.
        indicator = StatusIndicator(gpio, 18, timer, clock=lambda: math.ceil(time.monotonic()) + 0.625)
        release, waiting = threading.Event(), threading.Event()

        def fake_decide():
            waiting.set()
            release.wait(timeout=5)

        decision_thread = threading.Thread(target=fake_decide)
        with contextlib.redirect_stdout(TimerOutput()):
            indicator.start()
            try:
                timer.apply('set_start_timer', 1)
                decision_thread.start()
                self.assertTrue(waiting.wait(1))
                indicator.refresh()
                self.assertEqual(gpio.output.call_args.args, (18, gpio.LOW))
                indicator.set_recording(True)
                self.assertEqual(gpio.output.call_args.args, (18, gpio.HIGH))
                self.assertTrue(finished.wait(3))
                self.assertTrue(decision_thread.is_alive())
                self.assertEqual(gpio.output.call_args.args, (18, gpio.HIGH))
                indicator.set_recording(False)
            finally:
                release.set()
                if decision_thread.ident is not None:
                    decision_thread.join(timeout=1)
                indicator.close()
        self.assertFalse(indicator.thread.is_alive())
        self.assertEqual(gpio.output.call_args.args, (18, gpio.LOW))
