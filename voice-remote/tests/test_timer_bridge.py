from pathlib import Path
import socketserver
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from timer_bridge import TimerBridge, TimerProxy
from timer_controller import PresentationTimer


@unittest.skipUnless(hasattr(socketserver, 'ThreadingUnixStreamServer'), 'Pi Unix socket test')
class TimerBridgeTests(unittest.TestCase):
    def test_manual_and_voice_share_one_timer(self):
        now = [0.0]
        timer = PresentationTimer(clock=lambda: now[0])
        bridge = TimerBridge(timer)
        try:
            voice = TimerProxy(bridge.path)
            timer.apply('set_timer', 5)  # Window controls.
            voice.apply('start_timer')
            now[0] = 2
            self.assertEqual(timer.snapshot()['remaining_seconds'], 3)
            timer.apply('pause_timer')
            now[0] = 20
            self.assertEqual(voice.snapshot()['remaining_seconds'], 3)
            voice.apply('start_timer')
            now[0] = 23
            self.assertEqual(timer.snapshot()['state'], 'FINISHED')
            self.assertEqual(voice.poll_events(), [])
            self.assertEqual(timer.poll_events(), ['FINISHED'])
            timer.apply('reset_timer')
            self.assertEqual(voice.snapshot()['state'], 'IDLE')
        finally:
            bridge.close()
