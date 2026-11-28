"""Read the growing ALSA PCM file while the presenter is still holding the button."""
import json
import logging
from pathlib import Path
from threading import Event, Thread

from audio import SAMPLE_RATE, read_recording
from digits import MODELS


class LiveEnglishRecognizer:
    def __init__(self, model_dir):
        import vosk

        vosk.SetLogLevel(-1)
        self.model = vosk.Model(str(Path(model_dir) / MODELS["en"]))
        self.finished = Event()
        self.thread = None
        logging.getLogger(__name__).info("STT model=Vosk English (live)")

    def start(self, pcm_path):
        self.finished.clear()
        self.text = ""
        self.thread = Thread(target=self._read_while_recording, args=(pcm_path,))
        self.thread.start()

    def _read_while_recording(self, path):
        from vosk import KaldiRecognizer

        decoder = KaldiRecognizer(self.model, SAMPLE_RATE)
        parts = []
        chunk_bytes = SAMPLE_RATE * 2 * 40 // 1000
        with open(path, "rb") as pcm:
            while True:
                # finish() is called after arecord closes the file. Drain its last chunk.
                writer_closed = self.finished.is_set()
                chunk = pcm.read(chunk_bytes)
                if chunk:
                    if decoder.AcceptWaveform(chunk):
                        parts.append(json.loads(decoder.Result())["text"])
                elif writer_closed:
                    break
                else:
                    self.finished.wait(0.01)
        parts.append(json.loads(decoder.FinalResult())["text"])
        self.text = " ".join(part for part in parts if part)

    def finish(self):
        self.finished.set()
        self.thread.join()
        self.thread = None
        return self.text

    def cancel(self):
        if self.thread is not None:
            self.finish()

    def recognize(self, wav_path):
        from vosk import KaldiRecognizer

        rate, pcm = read_recording(wav_path)
        if self.thread is not None:
            text = self.finish()
            return text if pcm else ""
        if not pcm:
            return ""
        # The --recognize-wav check also works without a live microphone.
        decoder = KaldiRecognizer(self.model, rate)
        decoder.AcceptWaveform(pcm)
        return json.loads(decoder.FinalResult())["text"]
