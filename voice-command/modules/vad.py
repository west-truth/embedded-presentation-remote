"""16kHz 녹음에서 발화를 찾고 앞뒤 문맥을 포함한 한 구간을 반환한다."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Literal, TYPE_CHECKING

from .audio import MAX_RECORDING_SECONDS, MIN_RECORDING_SECONDS, SAMPLE_RATE
from .config import PROJECT_DIR

if TYPE_CHECKING:
    import numpy as np

MODEL_NAME = "silero_vad.onnx"
SILERO_WINDOW = 512
ENERGY_FRAME = SAMPLE_RATE // 50
MIN_AC_RMS = 0.0025
PRE_ROLL = SAMPLE_RATE * 350 // 1000
POST_ROLL = SAMPLE_RATE * 300 // 1000
EDGE_PAD = SAMPLE_RATE * 150 // 1000
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class SpeechDetectionResult:
    samples: np.ndarray | None
    method: Literal["silero_vad", "energy_fallback"]
    speech_ms: int
    cropped_ms: int
    total_ms: int
    start_ms: int
    end_ms: int
    clipped_ratio: float
    skip_reason: str | None = None


def find_vad_model(configured=None):
    candidates = (PROJECT_DIR / "model" / MODEL_NAME,
                  PROJECT_DIR.parent / "voice-remote" / "model" / MODEL_NAME)
    if configured is not None:
        path = Path(configured).expanduser()
        candidates = (path / MODEL_NAME if path.is_dir() else path, *candidates)
    return next((path for path in candidates if path.is_file()), None)


def _milliseconds(sample_count):
    return round(sample_count * 1000 / SAMPLE_RATE)


def _remove_dc_and_rumble(samples):
    import numpy as np

    samples = np.asarray(samples, dtype=np.float32)
    window = 256  # 16 ms at 16 kHz
    if len(samples) < window:
        return samples - np.mean(samples)

    # Reuse the edge-padded buffer for a precise float64 running sum.
    sums = np.empty(len(samples) + window, dtype=np.float64)
    sums[0] = 0
    padded = sums[1:]
    left_pad = window // 2
    sample_end = left_pad + len(samples)
    padded[:left_pad] = samples[0]
    padded[left_pad:sample_end] = samples
    padded[sample_end:] = samples[-1]
    np.cumsum(padded, out=padded)
    moving_mean = np.empty_like(samples)
    np.subtract(sums[window:], sums[:-window], out=moving_mean)
    moving_mean /= window
    return np.subtract(samples, moving_mean, out=moving_mean)


def _speech_band_varies(power):
    import numpy as np

    # FFT bins are 50 Hz apart for these 20 ms frames.
    total = np.maximum(power.sum(axis=1), np.finfo(power.dtype).tiny)
    shares = np.column_stack((power[:, 6:20].sum(axis=1), power[:, 20:70].sum(axis=1))) / total[:, None]
    low, high = np.percentile(shares, (20, 90), axis=0)
    return np.any(high - low >= .2)


def _energy_segments(samples, noise_rms=None):
    import numpy as np

    frames = samples[:len(samples) // ENERGY_FRAME * ENERGY_FRAME].reshape(-1, ENERGY_FRAME)
    frames_ac = frames - np.mean(frames, axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames_ac ** 2, axis=1))
    audible = rms >= MIN_AC_RMS
    if not np.any(audible):
        return []
    power = np.abs(np.fft.rfft(frames_ac[audible] * np.hanning(ENERGY_FRAME), axis=1)) ** 2
    if noise_rms is None:
        noise_rms, loud = np.percentile(rms, (20, 90))
        # A dense utterance can raise the floor. Relax it when levels or speech bands change.
        if loud >= MIN_AC_RMS and (loud >= 1.8 * max(noise_rms, .0003)
                                   or _speech_band_varies(power)):
            noise_rms = min(noise_rms, .25 * loud)
    active = rms >= max(MIN_AC_RMS, 2.5 * noise_rms)
    # Reject residual rumble dominated by the 0 and 50 Hz bins.
    active[audible] &= power[:, 2:].sum(axis=1) > power[:, :2].sum(axis=1)
    qualified = np.zeros_like(active)
    counts = np.convolve(active.astype(np.int8), np.ones(4, dtype=np.int8), mode="valid")
    for start in np.flatnonzero(counts >= 3):
        qualified[start:start + 4] = True
    edges = np.flatnonzero(np.diff(np.r_[False, active & qualified, False])) * ENERGY_FRAME
    return list(zip(edges[::2], edges[1::2]))


class SpeechDetector:
    def __init__(self, model_path=None, *, noise_rms: float | None = None):
        self.model_path = model_path
        self.noise_rms = noise_rms
        self._vad = None
        self._failed_model = None

    def silero_ready(self):
        model = find_vad_model(self.model_path)
        return model is not None and model != self._failed_model

    def _silero(self):
        if self._vad is not None:
            return self._vad
        model = find_vad_model(self.model_path)
        if model is None or model == self._failed_model:
            return None
        try:
            import sherpa_onnx
        except ImportError:
            return None

        config = sherpa_onnx.VadModelConfig()
        config.silero_vad.model = str(model)
        config.silero_vad.window_size = SILERO_WINDOW
        config.silero_vad.min_speech_duration = .08
        config.silero_vad.min_silence_duration = .25
        config.silero_vad.threshold = .30
        config.sample_rate = SAMPLE_RATE
        config.num_threads = 1
        config.provider = "cpu"
        try:
            self._vad = sherpa_onnx.VoiceActivityDetector(
                config, buffer_size_in_seconds=MAX_RECORDING_SECONDS + 1,
            )
        except (RuntimeError, OSError, ValueError) as error:
            self._failed_model = model
            LOG.warning("Silero VAD 모델 로드 실패 · 에너지 감지로 전환 · %s", error)
        return self._vad

    @staticmethod
    def _silero_segments(vad, samples):
        import numpy as np

        vad.reset()
        for offset in range(0, len(samples), SILERO_WINDOW):
            chunk = samples[offset:offset + SILERO_WINDOW]
            if len(chunk) < SILERO_WINDOW:
                chunk = np.pad(chunk, (0, SILERO_WINDOW - len(chunk)))
            vad.accept_waveform(chunk)
        vad.flush()

        segments = []
        while not vad.empty():
            segment = vad.front
            start = max(0, segment.start)
            end = min(len(samples), segment.start + len(segment.samples))
            if start < end:
                segments.append((start, end))
            vad.pop()
        return segments

    def detect(self, samples: np.ndarray) -> SpeechDetectionResult:
        import numpy as np

        samples = np.asarray(samples, dtype=np.float32)
        if samples.ndim != 1:
            raise ValueError("발화 감지에는 모노 PCM이 필요합니다.")
        vad = self._silero()
        method = "silero_vad" if vad is not None else "energy_fallback"
        total_ms = _milliseconds(len(samples))
        clipped = float(np.mean((samples <= -1.0) | (samples >= 32767 / 32768))) if samples.size else 0.0

        if len(samples) < SAMPLE_RATE * MIN_RECORDING_SECONDS or clipped == 1.0:
            reason = "녹음이 너무 짧습니다." if len(samples) < SAMPLE_RATE * MIN_RECORDING_SECONDS else "녹음 전체가 포화되었습니다."
            return SpeechDetectionResult(None, method, 0, 0, total_ms, 0, 0, clipped, reason)

        samples = _remove_dc_and_rumble(samples)
        if vad is not None:
            segments = self._silero_segments(vad, samples)
        else:
            segments = _energy_segments(samples, self.noise_rms)
        if not segments:
            return SpeechDetectionResult(None, method, 0, 0, total_ms, 0, 0, clipped,
                                         "발화를 감지하지 못했습니다.")

        start = max(0, segments[0][0] - PRE_ROLL)
        end = min(len(samples), segments[-1][1] + POST_ROLL)
        cropped = samples[start:end]
        padded = np.pad(cropped, (EDGE_PAD, EDGE_PAD))
        speech = sum(last - first for first, last in segments)
        return SpeechDetectionResult(padded, method, _milliseconds(speech),
                                     _milliseconds(end - start), total_ms, _milliseconds(start),
                                     _milliseconds(end), clipped)
