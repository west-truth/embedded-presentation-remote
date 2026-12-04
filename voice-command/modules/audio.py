"""arecord로 녹음하고 Sherpa-ONNX로 한국어를 받아쓴다."""
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .config import PROJECT_DIR

MAX_RECORDING_SECONDS = 5
RECORDING_TAIL_SECONDS = 0.20
MIN_RECORDING_SECONDS = 0.125
SAMPLE_RATE = 16000
LOG = logging.getLogger(__name__)

ZIPFORMER_FILES = {
    "encoder": "encoder-epoch-99-avg-1.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1.onnx",
    "joiner": "joiner-epoch-99-avg-1.int8.onnx",
    "tokens": "tokens.txt",
}


def start_recording(path, device):
    if sys.platform != "linux":
        raise OSError("마이크 녹음은 Linux의 arecord가 필요합니다.")
    # raw PCM은 arecord를 중간에 종료해도 WAV 헤더 복구가 필요 없다.
    return subprocess.Popen(
        ["arecord", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-c", "1",
         "-r", str(SAMPLE_RATE), "--period-time=20000", "--buffer-time=100000",
         "-d", str(MAX_RECORDING_SECONDS), str(path)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={**os.environ, "LC_ALL": "C"}, start_new_session=True,
    )


def stop_recording(process, tail_seconds=0):
    sent_sigint = False
    if process.poll() is None and tail_seconds:
        time.sleep(tail_seconds)
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
        sent_sigint = True
    try:
        _, errors = process.communicate(timeout=1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return process.returncode
    status = process.returncode
    if sent_sigint and (status == -signal.SIGINT or (
            status == 1 and (not errors.strip() or b"Interrupted system call" in errors))):
        return 0
    return status


def read_samples(path):
    """길이와 포화를 확인하고 원본을 16kHz float32 PCM으로 변환한다."""
    import numpy as np

    pcm = Path(path).read_bytes()
    samples = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2")
    if len(samples) < SAMPLE_RATE * MIN_RECORDING_SECONDS:
        return None
    clipped = float(np.mean((samples == -32768) | (samples == 32767)))
    if clipped >= .01:
        LOG.warning("마이크 입력 포화 · 전체 샘플의 %.1f%%", 100 * clipped)
    if clipped == 1:
        return None
    return samples.astype(np.float32) / 32768


def find_model_dir(configured=None):
    if configured is not None:
        roots = (Path(configured).expanduser(),)
    else:
        roots = (PROJECT_DIR / "model", PROJECT_DIR.parent / "voice-remote" / "model")
    for root in roots:
        for folder in (root / "sensevoice-ko", root):
            if all((folder / name).is_file() for name in ("model.int8.onnx", "tokens.txt")):
                return folder
        if all((root / name).is_file() for name in ZIPFORMER_FILES.values()):
            return root
    raise FileNotFoundError("완전한 Sherpa-ONNX 모델이 없습니다. 모델 경로: " +
                            ", ".join(str(path) for path in roots))


class SpeechRecognizer:
    def __init__(self, model_dir=None, threads=2):
        self.model_dir = model_dir
        self.threads = threads
        self.model = None
        self.offline = False

    def _load(self):
        folder = find_model_dir(self.model_dir)
        try:
            import sherpa_onnx
        except ImportError as error:
            raise OSError("음성 인식에 sherpa-onnx가 필요합니다.") from error

        self.offline = (folder / "model.int8.onnx").is_file() and (folder / "tokens.txt").is_file()
        if self.offline:
            self.model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(folder / "model.int8.onnx"), tokens=str(folder / "tokens.txt"),
                language="ko", use_itn=True, num_threads=self.threads, provider="cpu",
            )
        else:
            files = {name: str(folder / file) for name, file in ZIPFORMER_FILES.items()}
            self.model = sherpa_onnx.OnlineRecognizer.from_transducer(
                **files, num_threads=self.threads, sample_rate=SAMPLE_RATE,
                feature_dim=80, decoding_method="greedy_search", provider="cpu",
            )

    def recognize(self, samples):
        if self.model is None:
            self._load()
        stream = self.model.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        if self.offline:
            self.model.decode_stream(stream)
            return stream.result.text.strip()

        import numpy as np

        stream.accept_waveform(SAMPLE_RATE, np.zeros(int(SAMPLE_RATE * .66), dtype=np.float32))
        stream.input_finished()
        while self.model.is_ready(stream):
            self.model.decode_stream(stream)
        return self.model.get_result(stream).strip()
