import json
import logging
from pathlib import Path

from audio import read_recording
from decision_pages import SMALL, TENS


LOG = logging.getLogger(__name__)
MODELS = {"en": "vosk-model-small-en-us-0.15"}
DIGITS = SMALL[:10]  # zero, one, ..., nine
# 번호 순서대로 담으면 "twelve"의 위치가 바로 12다.
PAGE_NAMES = SMALL.copy()  # zero ~ nineteen
for ten in TENS:
    PAGE_NAMES.append(ten)
    for digit in DIGITS[1:]:
        PAGE_NAMES.append(ten + " " + digit)


def parse_digit_page(text, page_count, language):
    words = text.lower().split()
    if language != "en" or not words or len(words) > 4 or words[0] == "zero":
        return None

    page = 0
    for word in words:  # "one two": 0 → 1 → 12
        if word not in DIGITS:
            return None
        page = page * 10 + DIGITS.index(word)
    if page <= page_count:
        return page
    return None


def parse_slide_command(text, page_count):
    text = " ".join(text.lower().split())
    if text == "next":
        return "NEXT"
    if text == "previous":
        return "PREVIOUS"
    if text in PAGE_NAMES:
        page = PAGE_NAMES.index(text)
        if 1 <= page <= page_count:
            return page
        return None
    return parse_digit_page(text, page_count, "en")  # "one two"처럼 한 자리씩 말한 경우


class DigitRecognizer:
    def __init__(self, model_dir, language, slide_commands=False):
        import vosk

        model_path = Path(model_dir) / MODELS[language]
        if not model_path.is_dir():
            raise FileNotFoundError(f"Missing {model_path} (run bash download-model.sh --digits)")
        vosk.SetLogLevel(-1)
        self.model = vosk.Model(str(model_path))

        phrases = ["[unk]"]  # 목록에 없는 소리를 나타내는 Vosk 단어
        phrases.extend(DIGITS)
        for first in DIGITS:
            for second in DIGITS:
                phrases.append(first + " " + second)
        if slide_commands:
            phrases.extend(["next", "previous"])
            phrases.extend(PAGE_NAMES[10:])  # zero ~ nine은 위에서 이미 넣었다.
        self.grammar = json.dumps(phrases)
        LOG.info("STT model=Vosk (%s), commands=%s", language, "page / next / previous" if slide_commands else "digits")

    def recognize(self, path):
        from vosk import KaldiRecognizer

        rate, pcm = read_recording(path)
        if not pcm:
            return ""
        decoder = KaldiRecognizer(self.model, rate, self.grammar)
        decoder.AcceptWaveform(pcm)
        return json.loads(decoder.FinalResult())["text"]
