import re
import unicodedata
from functools import lru_cache
from pathlib import Path

INTENT_DIR = Path(__file__).resolve().parent / "intents"
SINO = dict(zip("일이삼사오육칠팔구", range(1, 10)))
SINO_NUMBER = re.compile(r"([일이삼사오육칠팔구]?백)?([일이삼사오육칠팔구]?십)?([일이삼사오육칠팔구])?")
NATIVE_ONES = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉".split(), range(1, 10)))
NATIVE_TENS = dict(zip("열 스물 서른 마흔 쉰 예순 일흔 여든 아흔".split(), range(10, 100, 10)))
SPLIT_DIGITS = re.compile(r"[0-9](?:\s+|[.,:/-]\s*)[0-9]|[+−-]\s*[0-9]")
JOINED_ENGLISH_NUMBER = re.compile(r"\b(page|slide|number)(?=[0-9])", re.IGNORECASE)
DIRECTIONAL_KOREAN = re.compile(
    r"(?:아까|다시)?이쪽(?:으로|로)?(?:다시)?(?:가(?:줘|주세요|죠)?|이동(?:해|해줘|해주세요)?)[.!?。]*"
)


@lru_cache(maxsize=2)
def load_intents(language):
    from hassil import Intents

    with (INTENT_DIR / f"{language}.yaml").open(encoding="utf-8") as source:
        return Intents.from_yaml(source)


def korean_number(word):
    sino = SINO_NUMBER.fullmatch(word)
    if sino and word:
        hundreds, tens, ones = sino.groups()
        return (
            (SINO.get(hundreds[:-1], 1) * 100 if hundreds else 0)
            + (SINO.get(tens[:-1], 1) * 10 if tens else 0)
            + SINO.get(ones, 0)
        )

    if word in NATIVE_ONES:
        return NATIVE_ONES[word]
    if word == "스무":
        return 20
    for prefix, tens in NATIVE_TENS.items():
        if word.startswith(prefix):
            rest = word[len(prefix):]
            # STT may transcribe a native number as mixed text, such as 열2.
            if len(rest) == 1 and "1" <= rest <= "9":
                return tens + int(rest)
            if not rest or rest in NATIVE_ONES:
                return tens + NATIVE_ONES.get(rest, 0)
    return None


def parse_page(text, page_count, language="ko"):
    from hassil import RangeSlotList, recognize_all

    text = unicodedata.normalize("NFKC", text).strip()
    if page_count < 1 or SPLIT_DIGITS.search(text):
        return None

    if language == "en":
        text = JOINED_ENGLISH_NUMBER.sub(r"\1 ", text)
        numbers = RangeSlotList(name="page_number", start=1, stop=page_count)
        matches = recognize_all(text, load_intents("en"), slot_lists={"page_number": numbers})
    else:
        text = "".join(text.split())
        if DIRECTIONAL_KOREAN.fullmatch(text):
            return None
        matches = recognize_all(text, load_intents("ko"))

    pages = set()
    for match in matches:
        value = match.entities["page"].value
        if language == "en":
            page = int(value)
        else:
            word = "".join(value.split())
            page = int(word) if re.fullmatch(r"[0-9]{1,4}", word) else korean_number(word)
        if page is not None and 1 <= page <= page_count:
            pages.add(page)
    return pages.pop() if len(pages) == 1 else None
