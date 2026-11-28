from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mic_check import GAIN, RATE, SpeechLevels, analyze_pcm, calibrate


class MicCalibrationTests(unittest.TestCase):
    def test_live_borderline_reading_does_not_change_gain(self):
        levels = SpeechLevels(-55, 2.5, -9.1, 0, -3.76)
        with patch('mic_check.measure', return_value=levels), patch('mic_check.mixer') as mixer:
            with redirect_stdout(StringIO()):
                calibrate(0, 0, (0, 23.81), 23.81 / 16)
        mixer.assert_not_called()

    def test_loud_peak_prevents_boost_even_when_typical_peaks_are_quiet(self):
        quiet = np.full(RATE, 15, dtype='<i2')
        voice = (8192 * np.sin(np.arange(RATE) * (2 * np.pi * 440 / RATE))).astype('<i2')
        voice[0] = 32112
        levels = analyze_pcm(np.concatenate((quiet, voice, quiet, quiet, quiet)).tobytes())
        self.assertAlmostEqual(levels.peak_dbfs, -12, delta=0.1)
        self.assertGreater(levels.max_dbfs, -0.2)
        with patch('mic_check.measure', return_value=levels), patch('mic_check.mixer') as mixer:
            with redirect_stdout(StringIO()):
                calibrate(0, 0, (0, 23.81), 23.81 / 16)
        mixer.assert_not_called()

    def test_interrupted_verification_restores_original_setting(self):
        levels = SpeechLevels(-55, 1, -12, 0, -12)
        with (patch('mic_check.measure', side_effect=[levels, KeyboardInterrupt]),
              patch('mic_check.gain_db', return_value=5.95),
              patch('mic_check.mixer', return_value=': values=0') as mixer,
              redirect_stdout(StringIO())):
            with self.assertRaises(KeyboardInterrupt):
                calibrate(0, 0, (0, 23.81), 23.81 / 16)
        self.assertEqual([call.args for call in mixer.call_args_list], [
            ('--', 'sset', 'Mic', '6.00dB', 'capture'), ('cset', GAIN, '0'), ('cget', GAIN),
        ])
