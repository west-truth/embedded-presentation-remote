import logging
import os
import signal
import subprocess
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory


MAX_RECORDING_SECONDS = 5
MIN_RECORDING_SECONDS = 0.125
RECORDING_TAIL_SECONDS = 0.20
SAMPLE_RATE = 16000
MIN_RMS = 0.003
LOG = logging.getLogger(__name__)

MODEL_FILES = {
    "encoder": "encoder-epoch-99-avg-1.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1.onnx",
    "joiner": "joiner-epoch-99-avg-1.int8.onnx",
    "tokens": "tokens.txt",
}


def start_recording(path, device):
    # Use raw PCM so an interrupted ALSA read cannot leave an invalid WAV header.
    path.unlink(missing_ok=True)
    return subprocess.Popen(
        ["arecord", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-c", "1",
         "-r", str(SAMPLE_RATE), "--period-time=20000", "--buffer-time=100000",
         "-d", str(MAX_RECORDING_SECONDS), str(path)],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env={**os.environ, "LC_ALL": "C"},
        start_new_session=True,
    )


def wait_for_capture(process, path):
    deadline = time.monotonic() + 0.6
    while process.poll() is None and time.monotonic() < deadline:
        if path.exists() and path.stat().st_size > 0:
            return True
        time.sleep(0.01)
    return False


def stop_recording(process, tail_seconds=0):
    if process.poll() is None:
        time.sleep(tail_seconds)
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
    _, errors = process.communicate()
    status = process.returncode
    # arecord를 Ctrl+C와 같은 신호로 끝내면 이 값도 정상 종료다.
    if status == -signal.SIGINT or (status == 1 and b"Interrupted system call" in errors):
        return 0
    if status:
        LOG.warning("arecord exited with status %d: %s", status, errors.decode(errors="replace").strip())
    return status


def pcm_to_wave(pcm_path):
    samples = pcm_path.read_bytes()
    if not samples or len(samples) % 2:
        raise ValueError("No complete 16-bit samples were recorded")

    wav_path = pcm_path.with_suffix(".wav")
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples)
    return wav_path


def read_recording(path):
    import numpy as np

    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError("Expected a mono 16-bit PCM WAV")
        rate = wav.getframerate()
        pcm = wav.readframes(wav.getnframes())

    samples = np.frombuffer(pcm, dtype="<i2")
    if len(samples) < rate * MIN_RECORDING_SECONDS:
        return rate, b""
    clipped = float(np.mean((samples == -32768) | (samples == 32767)))
    if clipped >= 0.01:
        LOG.warning("Audio clipped: %.1f%% of samples at full scale in %.2f s", clipped * 100, len(samples) / rate)
    samples = samples.astype(np.float32) / 32768
    if np.sqrt(np.mean(samples ** 2)) < MIN_RMS:
        return rate, b""
    return rate, pcm


def write_page_hints(path, page_count):
    digits = " 일이삼사오육칠팔구"
    with path.open("w", encoding="utf-8") as hints:
        # Prioritize short page commands without expanding the decoder for a large PDF.
        for page in range(1, min(page_count, 99) + 1):
            tens, ones = divmod(page, 10)
            korean = (digits[tens] if tens > 1 else "") + ("십" if tens else "")
            if ones:
                korean += digits[ones]
            for number in (korean, str(page)):
                for unit in ("쪽", "쪽으로", "페이지로"):
                    hints.write(f"{number} {unit}\n")


class SpeechRecognizer:
    def __init__(self, model_dir, threads, page_count=None, language="ko", use_itn=False):
        import sherpa_onnx

        model_dir = Path(model_dir)
        sensevoice_dir = model_dir / "sensevoice-ko"
        if (sensevoice_dir / "model.int8.onnx").is_file():
            model_dir = sensevoice_dir

        offline_model = model_dir / "model.int8.onnx"
        self.offline = offline_model.is_file()
        if self.offline:
            tokens = model_dir / "tokens.txt"
            if not tokens.is_file():
                raise FileNotFoundError(f"Missing {tokens}; run bash download-model.sh")
            self.model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(offline_model), tokens=str(tokens), language=language,
                use_itn=use_itn, num_threads=threads, provider="cpu",
            )
            LOG.info("STT model=SenseVoiceSmall (%s)", language)
            return

        if language != "ko":
            raise ValueError("English tests require SenseVoiceSmall; run bash download-model.sh")

        paths = {name: model_dir / filename for name, filename in MODEL_FILES.items()}
        missing = [str(path) for path in paths.values() if not path.is_file()]
        if missing:
            raise FileNotFoundError(f"No complete speech model in {model_dir}; run bash download-model.sh")

        # An existing streaming Zipformer directory still works with --model-dir.
        with TemporaryDirectory(prefix="voice-page-hints-") as directory:
            options = {"decoding_method": "greedy_search"}
            if page_count is not None:
                vocab = model_dir / "bpe.vocab"
                if not vocab.is_file():
                    raise FileNotFoundError(f"Missing {vocab}; run bash download-model.sh")
                hints = Path(directory) / "page-hints.txt"
                write_page_hints(hints, page_count)
                options.update(
                    decoding_method="modified_beam_search", max_active_paths=4,
                    modeling_unit="bpe", bpe_vocab=str(vocab), hotwords_file=str(hints), hotwords_score=1.2,
                )
            self.model = sherpa_onnx.OnlineRecognizer.from_transducer(
                **{name: str(path) for name, path in paths.items()},
                num_threads=threads,
                sample_rate=SAMPLE_RATE,
                feature_dim=80,
                provider="cpu",
                **options,
            )
        LOG.info("STT model=Streaming Zipformer (ko)")

    def recognize(self, path):
        import numpy as np

        rate, pcm = read_recording(path)
        if not pcm:
            return ""

        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        stream = self.model.create_stream()
        stream.accept_waveform(rate, samples)
        if self.offline:
            self.model.decode_stream(stream)
            return stream.result.text.strip()

        # Follow sherpa-onnx's single-file online transducer example for Zipformer.
        stream.accept_waveform(rate, np.zeros(int(rate * 0.66), dtype=np.float32))
        stream.input_finished()
        while self.model.is_ready(stream):
            self.model.decode_stream(stream)
        return self.model.get_result(stream).strip()
