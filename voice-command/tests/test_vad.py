from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import vad
from modules.audio import SAMPLE_RATE


def tone(length, dbfs):
    amplitude = np.sqrt(2) * 10 ** (dbfs / 20)
    return (amplitude * np.sin(2 * np.pi * 200 * np.arange(length) / SAMPLE_RATE)).astype(np.float32)


class EnergyVadTests(unittest.TestCase):
    def setUp(self):
        self.detector = vad.SpeechDetector()
        self.enterContext(patch("modules.vad.find_vad_model", return_value=None))

    def test_dc_only_has_no_speech(self):
        for level in (100, 16384):
            with self.subTest(level=level):
                result = self.detector.detect(np.full(SAMPLE_RATE, level / 32768, dtype=np.float32))
                self.assertIsNone(result.samples)
                self.assertEqual(result.method, "energy_fallback")
                self.assertEqual(result.speech_ms, 0)
                self.assertEqual(result.total_ms, 1000)
                self.assertTrue(result.skip_reason)

    def test_isolated_impulses_do_not_pass_continuity_check(self):
        samples = np.zeros(4 * SAMPLE_RATE, dtype=np.float32)
        onset = SAMPLE_RATE - 8  # Force the longer impulses to straddle frame boundaries.
        for length in (1, 16, 320):
            with self.subTest(length=length):
                samples[onset:onset + length] = 30000 / 32768
                result = self.detector.detect(samples)
                self.assertIsNone(result.samples)
                self.assertEqual(result.speech_ms, 0)
                samples[onset:onset + length] = 0

    def test_quiet_and_short_utterances_get_padded_crops(self):
        cases = ((4000, 1200, 1900, -49), (1000, 300, 200, -45))
        for total, start, duration, dbfs in cases:
            with self.subTest(total=total, duration=duration):
                samples = np.full(total * 16, .125, dtype=np.float32)
                samples[start * 16:(start + duration) * 16] += tone(duration * 16, dbfs)
                result = self.detector.detect(samples)
                self.assertIsNone(result.skip_reason)
                self.assertEqual((result.speech_ms, result.cropped_ms, result.total_ms),
                                 (duration, duration + 250, total))
                self.assertEqual((result.start_ms, result.end_ms), (start - 100, start + duration + 150))
                self.assertEqual(result.samples.dtype, np.float32)
                np.testing.assert_array_equal(result.samples,
                                              (samples - samples.mean())[result.start_ms * 16:result.end_ms * 16])

    def test_short_clip_full_of_speech_does_not_bias_its_noise_floor(self):
        result = self.detector.detect(tone(200 * 16, -45))
        self.assertEqual((result.start_ms, result.end_ms), (0, 200))
        self.assertEqual(result.speech_ms, 200)

    def test_too_short_and_fully_clipped_recordings_are_rejected(self):
        samples = np.full(124 * 16, .01, dtype=np.float32)
        short = self.detector.detect(samples)
        self.assertIn("짧", short.skip_reason)
        self.assertEqual(short.total_ms, 124)
        full = self.detector.detect(np.full(SAMPLE_RATE, 32767 / 32768, dtype=np.float32))
        self.assertIn("포화", full.skip_reason)
        self.assertEqual(full.clipped_ratio, 1.0)
        self.assertIsNone(full.samples)


class SileroVadTests(unittest.TestCase):
    def test_finds_explicit_local_and_sibling_models(self):
        with TemporaryDirectory() as folder:
            project = Path(folder) / "voice-command"
            local = project / "model" / vad.MODEL_NAME
            sibling = project.parent / "voice-remote" / "model" / vad.MODEL_NAME
            explicit = project.parent / "custom.onnx"
            for target in (local, sibling):
                target.parent.mkdir(parents=True)
            with patch("modules.vad.PROJECT_DIR", project):
                self.assertIsNone(vad.find_vad_model())
                sibling.touch()
                self.assertEqual(vad.find_vad_model(), sibling)
                local.touch()
                self.assertEqual(vad.find_vad_model(), local)
                explicit.touch()
                self.assertEqual(vad.find_vad_model(explicit), explicit)

    def test_missing_sherpa_falls_back_even_if_model_exists(self):
        with patch("modules.vad.find_vad_model", return_value=Path(vad.MODEL_NAME)), \
                patch.dict(sys.modules, {"sherpa_onnx": None}):
            result = vad.SpeechDetector().detect(tone(3200, -45))
        self.assertEqual(result.method, "energy_fallback")
        self.assertEqual(result.speech_ms, 200)

    def test_collects_all_segments_including_flush_and_preserves_gap(self):
        segments = [SimpleNamespace(start=3200, samples=[0.0] * 2400),
                    SimpleNamespace(start=11200, samples=[0.0] * 1600)]
        queue = []
        detector = Mock()

        def accept(_chunk):
            if detector.accept_waveform.call_count == 12:
                queue.append(segments[0])

        def flush():
            queue.append(segments[1])

        detector.accept_waveform.side_effect = accept
        detector.flush.side_effect = flush
        detector.empty.side_effect = lambda: not queue

        class MockVad:
            reset = detector.reset
            accept_waveform = detector.accept_waveform
            flush = detector.flush
            empty = detector.empty

            @property
            def front(self):
                return queue[0]

            def pop(self):
                queue.pop(0)

        config = SimpleNamespace(silero_vad=SimpleNamespace())
        sherpa = SimpleNamespace(VadModelConfig=Mock(return_value=config),
                                 VoiceActivityDetector=Mock(return_value=MockVad()))
        samples = np.linspace(.01, .1, 16000, dtype=np.float32)
        with patch("modules.vad.find_vad_model", return_value=Path(vad.MODEL_NAME)), \
                patch.dict(sys.modules, {"sherpa_onnx": sherpa}):
            result = vad.SpeechDetector().detect(samples)

        self.assertEqual(vars(config.silero_vad), {"model": vad.MODEL_NAME, "window_size": 512,
                                                 "min_speech_duration": .12, "min_silence_duration": .25,
                                                 "threshold": .45})
        self.assertEqual((config.sample_rate, config.num_threads, config.provider), (16000, 1, "cpu"))
        detector.reset.assert_called_once()
        detector.flush.assert_called_once()
        self.assertEqual(list(dict.fromkeys(call[0] for call in detector.method_calls)),
                         ["reset", "accept_waveform", "flush", "empty"])
        self.assertEqual(detector.accept_waveform.call_count, 32)
        self.assertTrue(all(len(call.args[0]) == 512 for call in detector.accept_waveform.call_args_list))
        self.assertEqual(result.method, "silero_vad")
        self.assertEqual((result.speech_ms, result.cropped_ms, result.total_ms), (250, 850, 1000))
        self.assertEqual((result.start_ms, result.end_ms), (100, 950))
        np.testing.assert_array_equal(result.samples, (samples - samples.mean())[1600:15200])
