"""16kHz 녹음에서 발화를 찾고 앞뒤 문맥을 포함한 한 구간을 반환한다."""
from __future__ import annotations

from dataclasses import dataclass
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
PRE_ROLL = SAMPLE_RATE * 100 // 1000
POST_ROLL = SAMPLE_RATE * 150 // 1000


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


def _energy_segments(samples):
    import numpy as np

    frames = samples[:len(samples) // ENERGY_FRAME * ENERGY_FRAME].reshape(-1, ENERGY_FRAME)
    frames_ac = frames - np.mean(frames, axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames_ac ** 2, axis=1))
    # A short clip can contain speech in nearly every frame. Limit its noise estimate.
    ceiling = .0015 if len(samples) <= SAMPLE_RATE // 2 else .02
    noise = float(np.clip(np.percentile(rms, 20), .0003, ceiling))
    active = rms >= max(MIN_AC_RMS, 2.5 * noise)
    qualified = np.zeros_like(active)
    counts = np.convolve(active.astype(np.int8), np.ones(4, dtype=np.int8), mode="valid")
    for start in np.flatnonzero(counts >= 3):
        qualified[start:start + 4] = True
    edges = np.flatnonzero(np.diff(np.r_[False, active & qualified, False])) * ENERGY_FRAME
    return list(zip(edges[::2], edges[1::2]))


class SpeechDetector:
    def __init__(self, model_path=None):
        self.model_path = model_path
        self._vad = None

    def _silero(self):
        if self._vad is not None:
            return self._vad
        model = find_vad_model(self.model_path)
        if model is None:
            return None
        try:
            import sherpa_onnx
        except ImportError:
            return None

        config = sherpa_onnx.VadModelConfig()
        config.silero_vad.model = str(model)
        config.silero_vad.window_size = SILERO_WINDOW
        config.silero_vad.min_speech_duration = .12
        config.silero_vad.min_silence_duration = .25
        config.silero_vad.threshold = .45
        config.sample_rate = SAMPLE_RATE
        config.num_threads = 1
        config.provider = "cpu"
        self._vad = sherpa_onnx.VoiceActivityDetector(
            config, buffer_size_in_seconds=MAX_RECORDING_SECONDS + 1,
        )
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

        samples = samples - np.mean(samples)
        segments = self._silero_segments(vad, samples) if vad is not None else _energy_segments(samples)
        if not segments:
            return SpeechDetectionResult(None, method, 0, 0, total_ms, 0, 0, clipped,
                                         "발화를 감지하지 못했습니다.")

        start = max(0, segments[0][0] - PRE_ROLL)
        end = min(len(samples), segments[-1][1] + POST_ROLL)
        speech = sum(last - first for first, last in segments)
        return SpeechDetectionResult(samples[start:end], method, _milliseconds(speech),
                                     _milliseconds(end - start), total_ms, _milliseconds(start),
                                     _milliseconds(end), clipped)
