"""Small, unit-bearing numeric candidates; no generated numeric option lists."""
import re
import unicodedata

from page_command import DIRECTIONAL_KOREAN, korean_number

NUM = r"[+-]?[영공일이삼사오육칠팔구십백한두세네다섯여섯일곱여덟아홉열스물무서른마흔쉰예순일흔여든아흔반0-9]+(?:\.[0-9]+)?"
# Spaces inside a numeric span are handled by normalization below, not in verbs.
PAGE = re.compile(rf"(?<![가-힣0-9])(?P<n>{NUM})\s*(?:번\s*째|쪽|페이지|장|슬라이드)")
NUMBER_SPAN = re.compile(rf"(?<![가-힣0-9])(?:제\s*)?(?P<n>{NUM})")
TIME = re.compile(rf"(?:(?<![가-힣0-9])|(?<=시간)|(?<=분))(?P<n>{NUM})\s*(?P<u>시간|분|초)(?:\s*(?P<half>반))?")
FACTORS = {"시간": 3600, "분": 60, "초": 1}


def number(word):
    if word == "반":
        return .5
    if word in ("영", "공"):
        return 0
    if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", word):
        return float(word)
    if '십' in word or '백' in word:
        word = word.translate(str.maketrans('123456789', '일이삼사오육칠팔구'))
    return korean_number(re.sub(r'^스무(?=.)', '스물', word))


def extract_candidates(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r'마이너스\s*', '-', text)
    # SenseVoice sometimes inserts a space between a Korean ten and a digit.
    text = re.sub(r"(열|스무|스물|서른|마흔|쉰|예순|일흔|여든|아흔)\s+(?=[1-9]|한|두|세|네|다섯|여섯|일곱|여덟|아홉)", r"\1", text)
    text = re.sub(r'페이\s+지', '페이지', text)
    text = re.sub(r'슬라이\s+드', '슬라이드', text)
    pages, durations = [], []
    if not DIRECTIONAL_KOREAN.fullmatch("".join(text.split())):
        for match in PAGE.finditer(text):
            value = number(match['n'])
            if value is not None and float(value).is_integer():
                pages.append({"span": match[0], "value": int(value)})
        # The decision chooses the number's role. Do not require STT to spell
        # '페이지' perfectly: '13페이요' still contains a usable 13 candidate.
        for match in NUMBER_SPAN.finditer(text):
            suffix = text[match.end():match.end()+1]
            if suffix and '가' <= suffix <= '힣' and not any(c.isdigit() for c in match['n']):
                continue  # '이동', '세팅'의 첫 글자는 숫자 후보가 아니다.
            value = number(match['n'])
            if (value is not None and float(value).is_integer()
                    and not any(c['value'] == int(value) for c in pages)):
                pages.append({"span": match[0], "value": int(value)})
    previous_end, previous_unit, group_start = -1, 0, 0
    for match in TIME.finditer(text):
        value = number(match['n'])
        if value is None:
            continue
        unit = FACTORS[match['u']]
        seconds = (value + (.5 if match['half'] else 0)) * unit
        if not float(seconds).is_integer():
            continue
        if durations and not text[previous_end:match.start()].strip() and unit < previous_unit:
            durations[-1]['value'] += int(seconds)
            durations[-1]['span'] = text[group_start:match.end()]
        else:
            group_start = match.start()
            durations.append({"span": match[0], "value": int(seconds)})
        previous_end, previous_unit = match.end(), unit
    return {"page": {f"p{i}": c for i, c in enumerate(pages)},
            "duration": {f"t{i}": c for i, c in enumerate(durations)}}
