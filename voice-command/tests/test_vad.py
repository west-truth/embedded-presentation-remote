from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import vad
from modules.audio import SAMPLE_RATE, read_samples


def tone(length, dbfs, frequency=200):
    amplitude = np.sqrt(2) * 10 ** (dbfs / 20)
    return (amplitude * np.sin(2 * np.pi * frequency * np.arange(length) / SAMPLE_RATE)).astype(np.float32)


def dense_utterance():
    # Two vowel-like bands at the same frame RMS, with speech in every 20 ms frame.
    frames = [tone(320, -45, frequency) for frequency in (450, 650, 1050, 1250, 1450)]
    return np.repeat(np.asarray(frames), 2, axis=0).ravel()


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
        cases = ((4000, 1200, 1900, -49, 850, 3400), (1000, 300, 200, -45, 0, 800))
        for total, start, duration, dbfs, crop_start, crop_end in cases:
            with self.subTest(total=total, duration=duration):
                samples = np.full(total * 16, .125, dtype=np.float32)
                samples[start * 16:(start + duration) * 16] += tone(duration * 16, dbfs)
                result = self.detector.detect(samples)
                self.assertIsNone(result.skip_reason)
                self.assertEqual((result.speech_ms, result.cropped_ms, result.total_ms),
                                 (duration, crop_end - crop_start, total))
                self.assertEqual((result.start_ms, result.end_ms), (crop_start, crop_end))
                self.assertEqual(result.samples.dtype, np.float32)
                expected = vad._remove_dc_and_rumble(samples)[crop_start * 16:crop_end * 16]
                np.testing.assert_array_equal(result.samples, np.pad(expected, (2400, 2400)))

    def test_startup_rumble_and_dc_are_attenuated_without_losing_speech(self):
        pop_length = SAMPLE_RATE // 10
        time = np.arange(pop_length) / SAMPLE_RATE
        samples = np.full(SAMPLE_RATE, .3, dtype=np.float32)
        samples[:pop_length] += .05 * np.sin(2 * np.pi * 25 * time)

        filtered = vad._remove_dc_and_rumble(samples)
        self.assertEqual(filtered.dtype, np.float32)
        interior = slice(128, pop_length - 128)
        self.assertLess(np.linalg.norm(filtered[interior]),
                        .26 * np.linalg.norm(samples[interior] - np.float32(.3)))
        np.testing.assert_array_equal(filtered[pop_length + 128:], 0)

        click = np.zeros_like(samples)
        click[2 * vad.ENERGY_FRAME - 8:2 * vad.ENERGY_FRAME + 8] = .9
        for label, noise in (("pop", samples), ("fan", tone(SAMPLE_RATE, -37, 100)), ("click", click)):
            with self.subTest(noise=label):
                result = self.detector.detect(noise)
                self.assertIsNone(result.samples)
                self.assertEqual(result.skip_reason, "발화를 감지하지 못했습니다.")
                self.assertEqual(result.speech_ms, 0)

        samples[4800:8000] += tone(3200, -35)
        self.assertEqual(self.detector.detect(samples).speech_ms, 200)

    def test_short_rumble_filter_uses_dc_mean(self):
        samples = np.array([.25, .5, .75])
        filtered = vad._remove_dc_and_rumble(samples)
        self.assertEqual(filtered.dtype, np.float32)
        np.testing.assert_array_equal(filtered, [-.25, 0, .25])

    def test_short_clip_full_of_speech_does_not_bias_its_noise_floor(self):
        samples = dense_utterance()
        rms = np.sqrt(np.mean(samples.reshape(-1, 320) ** 2, axis=1))
        self.assertLess(float(rms.max() / rms.min()), 1.01)
        result = self.detector.detect(samples)
        self.assertEqual((result.start_ms, result.end_ms), (0, 200))
        self.assertEqual(result.speech_ms, 200)

    def test_steady_fan_and_background_are_rejected_on_both_sides_of_half_second(self):
        rng = np.random.default_rng(42)
        for duration in (400, 480, 500, 520):
            length = duration * 16
            for samples in (tone(length, -37, 100), rng.normal(0, .014, length)):
                with self.subTest(duration=duration, level=float(np.std(samples))):
                    self.assertIsNone(self.detector.detect(samples).samples)

    def test_calibrated_noise_floor_controls_energy_threshold(self):
        samples = dense_utterance()
        self.assertIsNotNone(vad.SpeechDetector(noise_rms=.001).detect(samples).samples)
        self.assertIsNone(vad.SpeechDetector(noise_rms=.003).detect(samples).samples)
        fan = tone(400 * 16, -37, 100)
        self.assertIsNone(vad.SpeechDetector(noise_rms=.014).detect(fan).samples)

    def test_pcm_clipping_is_counted_before_dc_removal(self):
        raw = np.full(16000, 10000, dtype="<i2")
        raw[4800:8000] += np.rint(tone(3200, -25) * 32768).astype("<i2")
        raw[5000:5032] = 32767
        raw[6000:6016] = -32768
        with TemporaryDirectory() as folder:
            path = Path(folder) / "offset-clipping.pcm"
            path.write_bytes(raw.tobytes())
            samples = read_samples(path)
        self.assertEqual(samples[5000], 32767 / 32768)
        self.assertEqual(samples[6000], -1)
        result = self.detector.detect(samples)
        self.assertEqual(result.clipped_ratio, 48 / 16000)
        self.assertIsNotNone(result.samples)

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
    def test_delayed_detection_preserves_onset_and_pads_both_edges(self):
        samples = np.zeros(650 * 16, dtype=np.float32)
        samples[:108 * 16] = tone(108 * 16, -42, 2400)
        samples[208 * 16:450 * 16] = tone((450 - 208) * 16, -30)
        detector = vad.SpeechDetector()
        with patch.object(detector, "_silero", return_value=Mock()), \
                patch.object(detector, "_silero_segments", return_value=[(208 * 16, 450 * 16)]):
            result = detector.detect(samples)

        self.assertEqual(result.method, "silero_vad")
        self.assertEqual((result.start_ms, result.end_ms, result.cropped_ms), (0, 650, 650))
        self.assertEqual(result.speech_ms, 242)
        self.assertEqual(vad.EDGE_PAD, 2400)
        self.assertEqual(len(result.samples), len(samples) + 2 * vad.EDGE_PAD)
        np.testing.assert_array_equal(result.samples[:vad.EDGE_PAD], 0)
        np.testing.assert_array_equal(result.samples[-vad.EDGE_PAD:], 0)
        np.testing.assert_array_equal(result.samples[vad.EDGE_PAD:-vad.EDGE_PAD],
                                      vad._remove_dc_and_rumble(samples))
        self.assertGreater(float(np.max(np.abs(result.samples[vad.EDGE_PAD:vad.EDGE_PAD + 108 * 16]))), .01)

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
            result = vad.SpeechDetector().detect(dense_utterance())
        self.assertEqual(result.method, "energy_fallback")
        self.assertEqual(result.speech_ms, 200)

    def test_failed_silero_load_is_logged_and_cached_once(self):
        for error in (RuntimeError, OSError, ValueError):
            with self.subTest(error=error):
                config = SimpleNamespace(silero_vad=SimpleNamespace())
                sherpa = SimpleNamespace(VadModelConfig=Mock(return_value=config),
                                         VoiceActivityDetector=Mock(side_effect=error("bad model")))
                with patch("modules.vad.find_vad_model", return_value=Path(vad.MODEL_NAME)), \
                        patch.dict(sys.modules, {"sherpa_onnx": sherpa}):
                    detector = vad.SpeechDetector()
                    self.assertTrue(detector.silero_ready())
                    with self.assertLogs("modules.vad", level="WARNING") as logs:
                        for _ in range(2):
                            result = detector.detect(dense_utterance())
                            self.assertEqual(result.method, "energy_fallback")
                            self.assertEqual(result.speech_ms, 200)
                    self.assertFalse(detector.silero_ready())
                sherpa.VoiceActivityDetector.assert_called_once()
                self.assertEqual(len(logs.output), 1)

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
                                                 "min_speech_duration": .08, "min_silence_duration": .25,
                                                 "threshold": .30})
        self.assertEqual((config.sample_rate, config.num_threads, config.provider), (16000, 1, "cpu"))
        detector.reset.assert_called_once()
        detector.flush.assert_called_once()
        self.assertEqual(list(dict.fromkeys(call[0] for call in detector.method_calls)),
                         ["reset", "accept_waveform", "flush", "empty"])
        self.assertEqual(detector.accept_waveform.call_count, 32)
        self.assertTrue(all(len(call.args[0]) == 512 for call in detector.accept_waveform.call_args_list))
        self.assertEqual(result.method, "silero_vad")
        self.assertEqual((result.speech_ms, result.cropped_ms, result.total_ms), (250, 1000, 1000))
        self.assertEqual((result.start_ms, result.end_ms), (0, 1000))
        expected = vad._remove_dc_and_rumble(samples)
        np.testing.assert_array_equal(result.samples, np.pad(expected, (2400, 2400)))
