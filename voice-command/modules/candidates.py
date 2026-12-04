"""한국어 받아쓰기에서 페이지와 타이머의 숫자 후보를 추출한다."""
import math
import re
import unicodedata

SINO = dict(zip("일이삼사오육칠팔구", range(1, 10)))
SINO_NUMBER = re.compile(r"([일이삼사오육칠팔구]?백)?([일이삼사오육칠팔구]?십)?([일이삼사오육칠팔구])?")
NATIVE_ONES = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉".split(), range(1, 10)))
NATIVE_TENS = dict(zip("열 스물 서른 마흔 쉰 예순 일흔 여든 아흔".split(), range(10, 100, 10)))

DIRECTIONAL_KOREAN = re.compile(
    r"(?:아까|다시)?이쪽(?:으로|로)?(?:다시)?(?:가(?:줘|주세요|죠)?|이동(?:해|해줘|해주세요)?)[.!?。]*"
)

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


NUM = r"[+-]?[영공일이삼사오육칠팔구십백한두세네다섯여섯일곱여덟아홉열스물무서른마흔쉰예순일흔여든아흔반0-9]+(?:\.[0-9]+)?"
# Spaces inside a numeric span are handled by normalization below, not in verbs.
PAGE = re.compile(rf"(?<![가-힣0-9])(?:제\s*)?(?P<n>{NUM})\s*(?:번\s*째|쪽|페이지|장|슬라이드)")
NUMBER_SPAN = re.compile(rf"(?<![가-힣0-9])(?:제\s*)?(?P<n>{NUM})")
TIME = re.compile(rf"(?:(?<![가-힣0-9])|(?<=시간)|(?<=분))(?P<n>{NUM})\s*(?P<u>시간|분|초)(?:\s*(?P<half>반))?")
FACTORS = {"시간": 3600, "분": 60, "초": 1}


def number(word):
    if word == "반":
        return .5
    if word in ("영", "공"):
        return 0
    if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", word):
        value = float(word)
        return value if math.isfinite(value) else None
    if word.startswith(('-', '+')):
        value = number(word[1:])
        return -value if value is not None and word[0] == '-' else value
    if '십' in word or '백' in word:
        word = word.translate(str.maketrans('123456789', '일이삼사오육칠팔구'))
    return korean_number(re.sub(r'^스무(?=.)', '스물', word))


def compound_number(text, match):
    """'2:30', '1,000', '2-3'의 일부를 독립된 숫자로 읽지 않는다."""
    before, after = text[:match.start("n")], text[match.end("n"):]
    return bool(re.search(r"[0-9][.,:/-]\s*$", before) or
                re.match(r"[.,:/-]\s*[0-9]", after) or
                (before[-1:].isdigit() and match["n"].startswith("-")))


def extract_candidates(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r'마이너스\s*|[−–]\s*|(?<!\d)-\s+(?=\d)', '-', text)
    # SenseVoice sometimes inserts a space between a Korean ten and a digit.
    text = re.sub(r"(열|스무|스물|서른|마흔|쉰|예순|일흔|여든|아흔)\s+(?=[1-9]|한|두|세|네|다섯|여섯|일곱|여덟|아홉)", r"\1", text)
    text = re.sub(r'페이\s+지', '페이지', text)
    text = re.sub(r'슬라이\s+드', '슬라이드', text)
    pages, durations = [], []
    if not DIRECTIONAL_KOREAN.fullmatch("".join(text.split())):
        for match in PAGE.finditer(text):
            value = number(match['n'])
            if value is not None and float(value).is_integer() and not compound_number(text, match):
                pages.append({"span": match[0], "value": int(value)})
        # The decision chooses the number's role. Do not require STT to spell
        # '페이지' perfectly: '13페이요' still contains a usable 13 candidate.
        for match in NUMBER_SPAN.finditer(text):
            suffix = text[match.end():match.end()+1]
            if suffix and '가' <= suffix <= '힣' and not any(c.isdigit() for c in match['n']):
                continue  # '이동', '세팅'의 첫 글자는 숫자 후보가 아니다.
            if compound_number(text, match):
                continue
            value = number(match['n'])
            if (value is not None and float(value).is_integer()
                    and not any(c['value'] == int(value) for c in pages)):
                pages.append({"span": match[0], "value": int(value)})
    previous_end, previous_unit, group_start = -1, 0, 0
    for match in TIME.finditer(text):
        value = number(match['n'])
        if value is None or compound_number(text, match):
            continue
        unit = FACTORS[match['u']]
        half = .5 if match["half"] else 0
        seconds = (value + (-half if value < 0 else half)) * unit
        if not float(seconds).is_integer():
            continue
        if (seconds >= 0 and durations and durations[-1]['value'] >= 0
                and not text[previous_end:match.start()].strip() and unit < previous_unit):
            durations[-1]['value'] += int(seconds)
            durations[-1]['span'] = text[group_start:match.end()]
        else:
            group_start = match.start()
            durations.append({"span": match[0], "value": int(seconds)})
        previous_end, previous_unit = match.end(), unit
    return {"page": {f"p{i}": c for i, c in enumerate(pages)},
            "duration": {f"t{i}": c for i, c in enumerate(durations)}}
