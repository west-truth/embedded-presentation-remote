import json
import logging
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from digits import parse_digit_page, parse_slide_command
from page_command import parse_page


def get_command(text, args):
    if getattr(args, "slide_commands", False):
        return parse_slide_command(text, args.pages)
    if args.digits:
        return parse_digit_page(text, args.pages, args.language)
    if getattr(args, "local", False) or args.natural == "gemini-text":
        try:
            return args.presentation.decide(text)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            logging.warning("%s 판단 실패: %s", "로컬" if getattr(args, "local", False) else "Gemini", error)
            return None
    if args.natural:
        try:
            return classify_speech(text, args.pages, args.language, args.natural)
        except ConnectionError as error:
            logging.warning("%s", error)
            return None
    return parse_page(text, args.pages, args.language)


def classify_speech(text, page_count, language, model="kev"):
    if not text.strip():
        if model == "jev":
            logging.info("받아쓴 문장이 비어 있어 Jev 요청을 생략했습니다.")
        return None
    if model == "jev":
        return jev_command(text, page_count, language)
    body = json.dumps({"text": text, "page_count": page_count, "language": language, "model": model}).encode()
    request = Request("http://127.0.0.1:18765/classify", data=body,
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=5) as response:
            result = json.load(response)
        action = result["action"]
        if action in ("NEXT", "PREVIOUS"):
            return action
        page = result.get("page")
        if action == "GOTO" and type(page) is int and 1 <= page <= page_count:
            return page
    except (OSError, URLError, ValueError, KeyError, TypeError) as error:
        raise ConnectionError(f"PC classifier unavailable: {error}") from error
    return None


def jev_command(text, page_count, language="en"):
    choices = {"NEXT": "Move forward one slide now.", "PREVIOUS": "Move back one slide now.",
               "NONE": "No clear immediate command, unknown or out-of-range page, or multiple targets."}
    first, last = 1, page_count
    # Jev choice 한 질문에는 최대 255개 선택지를 넣을 수 있다.
    if page_count > 252:
        groups = {}
        for start in range(1, page_count + 1, 100):
            end = min(start + 99, page_count)
            groups[f"{start}-{end}"] = (start, end)
        for label in groups:
            choices[label] = f"Jump to an explicit page in the range {label} inclusive."
        selected = ask_jev(text, choices, language)
        if selected not in groups:
            return selected if selected in ("NEXT", "PREVIOUS") else None
        first, last = groups[selected]
        choices = {"NONE": "No single explicit destination in this range."}
    for page in range(first, last + 1):
        choices[str(page)] = f"Show page {page}."
    selected = ask_jev(text, choices, language)
    if selected in ("NEXT", "PREVIOUS"):
        return selected
    if selected in choices and selected.isdecimal():
        return int(selected)
    return None


def ask_jev(text, choices, language="en"):
    question = {"type": "choice", "criteria": choices,
                "instructions": "Choose the requested PDF destination or action. A spoken number or a short "
                                "page label is a request. For discussion, negation, an ambiguous or missing "
                                "number, or a page outside the choices, select NONE. Never guess a nearby page."}
    if language == "ko":
        question["instructions"] += " 한국어 받아쓰기에서 한글 십의 자리와 아라비아 숫자가 붙으면 하나의 수다. 예: 열3번째는 13번째다."
    body = {"model": "~typesafe/jev-latest", "state": text, "questions": {"action": question}}
    try:
        key = (Path.home() / ".config/voice-remote/openrouter.key").read_text(encoding="utf-8-sig").strip()
        request = Request("https://openrouter.ai/api/alpha/decisions", data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        logging.info("Jev 요청: %r", text)
        started = time.monotonic()
        with urlopen(request, timeout=5) as response:
            reply = json.load(response)
            action = reply["answers"]["action"]["choice"]
            logging.info("Jev 응답 [%s] -> %s (%.2f초)", reply["model"], action, time.monotonic() - started)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConnectionError(f"Jev unavailable: {error}") from error
    return action if isinstance(action, str) and action in choices else "NONE"
