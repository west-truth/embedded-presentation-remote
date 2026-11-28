"""Check page arguments before forwarding a model's decision to the keyboard."""
import re
import unicodedata

from page_command import korean_number


SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
ORDINALS = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()

EN_NUMBERS = {word: value for words in (SMALL, ORDINALS) for value, word in enumerate(words)}
for value, ten in enumerate(TENS, 2):
    EN_NUMBERS[ten] = value * 10
    EN_NUMBERS[ten[:-1] + "ieth"] = value * 10
    for digit in range(1, 10):
        for word in (SMALL[digit], ORDINALS[digit]):
            EN_NUMBERS[f"{ten} {word}"] = value * 10 + digit

EN_WORD = re.compile(r"\b(?:" + "|".join(sorted(EN_NUMBERS, key=len, reverse=True)) + r")\b")
ARABIC = re.compile(r"(?<![a-z0-9가-힣])\d+(?:st|nd|rd|th)?(?![a-z0-9])", re.IGNORECASE)
KO_PAGE = re.compile(r"([가-힣]+)\s*(?:번째|번\s*슬라이드|쪽|페이지|슬라이드)")
KO_COUNT = re.compile(r"([가-힣]+)\s*장(?=\s|만|씩|을|$)")


def page_values(text, page_count=None):
    text = " ".join(unicodedata.normalize("NFKC", text).lower().split())
    text = re.sub(r"(page|slide|페이지|슬라이드)(?=\d)", r"\1 ", text)
    text = re.sub(r"(?<![가-힣])열([0-9])(?=\s*(?:번|쪽|페이지|슬라이드))",
                  lambda m: str(10 + int(m[1])), text)
    # A fraction, signed number or unsupported magnitude must not turn into page 1.
    if re.search(r"[-−+]\s*\d|\d\s*[./,]\s*\d|\b(?:hundred|thousand|minus|negative|point|half)\b", text):
        return [None]
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text)
    values = [int(re.match(r"\d+", m[0])[0]) for m in ARABIC.finditer(text)]
    values.extend(EN_NUMBERS[m[0]] for m in EN_WORD.finditer(text))
    if page_count and re.search(r"\blast (?:slide|page)\b|마지막\s*(?:쪽|페이지|슬라이드)", text):
        values.append(page_count)
    for match in KO_PAGE.finditer(text):
        value = korean_number(match[1])
        if value is not None:
            values.append(value)
    for match in KO_COUNT.finditer(text):
        value = korean_number(match[1])
        if value is not None:
            values.append(value)
    return values


def refers_to_count(text):
    # "three slides" counts steps; "slide three" and "the third slide" identify a page.
    text = unicodedata.normalize("NFKC", text).lower()
    label = re.fullmatch(r"(?:i say )?([a-z -]+|\d+) (?:page|slide)[.!?]?", text.strip())
    if label and (label[1] in EN_NUMBERS or label[1].isdigit()):
        return False
    for match in re.finditer(r"\b(\d+|[a-z]+)\s+(?:slides?|pages?)\b", text):
        token = match[1]
        if token.isdigit() or token in SMALL or token in TENS:
            return True
    return bool(KO_COUNT.search(text) or re.search(r"\d\s*장", text))


def decide(text, page_count, action, confidence, minimum):
    return validate_action(text, page_count, action if confidence >= minimum else "NONE")


def validate_action(text, page_count, action):
    if action == "NONE":
        return {"action": "NONE", "page": None}
    values = page_values(text, page_count if action == "GOTO" else None)
    if action == "GOTO" and len(values) == 1 and not refers_to_count(text):
        page = values[0]
        if page is not None and 1 <= page <= page_count:
            return {"action": "GOTO", "page": page}
    if action in ("NEXT", "PREVIOUS") and (not values or values == [1]):
        return {"action": action, "page": None}
    return {"action": "NONE", "page": None}
