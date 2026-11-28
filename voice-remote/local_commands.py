"""Pi에서만 쓰는 한국어 리모컨. 선택한 PDF의 제목이나 별칭을 찾는다."""
import logging
import re
import unicodedata

from page_command import parse_page
from presentation import Presentation, page_texts


def compact(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(text.split()).strip(".!?。")


def slide_names(pdf):
    names = {}
    for number, text in enumerate(page_texts(pdf), 1):
        title = next((line.strip() for line in text.splitlines() if line.strip()), "")
        names[number] = [title] if title else []
    for page, aliases in slide_aliases(pdf, len(names)).items():
        names[page].extend(aliases)
    return names


def slide_aliases(pdf, page_count):
    # 예: 발표.pdf.commands.txt 에 "4 회로도 | 버튼 배선"을 한 줄로 적는다.
    aliases = {}
    commands = pdf.with_suffix(pdf.suffix + ".commands.txt")
    if commands.is_file():
        for line in commands.read_text(encoding="utf-8-sig").splitlines():
            fields = line.strip().split(maxsplit=1)
            if len(fields) == 2 and fields[0].isdecimal() and 1 <= int(fields[0]) <= page_count:
                aliases.setdefault(int(fields[0]), []).extend(
                    name.strip() for name in fields[1].split("|") if name.strip())
    return aliases


def choose(text, names, history):
    words = compact(text)
    # "가상 주소를 다시 보여 줘" → "가상주소". 설명문은 통째로 남아 일치하지 않는다.
    target = re.sub(r"(?:을|를|으로|로)?(?:다시)?(?:보여|띄워|열어|넘겨|가)(?:줘|주세요)$", "", words)
    target = target.removeprefix("아까").removeprefix("다시")
    if not target:
        return None
    if target in ("다음", "다음장", "다음쪽", "다음페이지"):
        return "NEXT"
    if target in ("이전", "이전장", "이전쪽", "이전페이지"):
        return "PREVIOUS"
    if target in ("첫장", "첫페이지", "처음"):
        return 1
    if target in ("마지막장", "마지막페이지", "마지막"):
        return len(names)
    if target in ("방금보던쪽", "방금보던페이지", "방금본쪽", "보던쪽"):
        return history[-2] if len(history) >= 2 else None

    matches = [page for page, aliases in names.items()
               if any(compact(alias) == target for alias in aliases)]
    if matches:
        return matches[0] if len(matches) == 1 else None
    return parse_page(text, len(names), "ko")


class LocalPresentation(Presentation):
    read_slides = staticmethod(slide_names)

    def decide(self, text):
        current, history = self.observe()
        if current is None:
            logging.info("선택한 MuPDF 창에 초점을 두세요.")
            return None
        command = choose(text, self.slides, history)
        logging.info("로컬 판단 [%s %s쪽] %r → %s", self.pdf.name, current, text, command or "NONE")
        if self.visible_page() == current:
            return command
        return None
