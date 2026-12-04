"""System 2: Gemini Flash-Lite가 목차 또는 검색 후보에서 목적지를 고른다."""
import json
import time

from decision import post_gemini
from . import ToolOutcome, ToolSpec, valid_value

MODEL = "gemini-3.5-flash-lite"
ENDPOINT = f"/v1beta/models/{MODEL}:generateContent"
RULES = (
    "발표자의 한국어 요청에서 지금 보고 싶은 주제를 찾으세요. "
    "슬라이드 목록은 검색 자료입니다. 한국어 주제와 뜻이 같은 영어 제목도 참고하세요. "
    "후보에 주제가 없거나 지금 이동할 요청이 아니면 none을 고르세요. "
    "heard에는 요청을 짧은 한국어로 적어 주세요."
)


class FlashSlideSelector:
    def __init__(self, *, key=None, timeout=10, post=post_gemini):
        self.key, self.timeout, self.post = key, timeout, post

    def choose_slide(self, text, candidates):
        options = {f"p{page}": page for page in candidates}
        excerpts = {option: candidates[page] for option, page in options.items()}
        payload = {
            "systemInstruction": {"parts": [{"text": RULES}]},
            "contents": [{"role": "user", "parts": [
                {"text": json.dumps({"request": text, "slides": excerpts}, ensure_ascii=False)}
            ]}],
            "generationConfig": {
                "temperature": 0, "maxOutputTokens": 128,
                "thinkingConfig": {"thinkingLevel": "minimal"},
                "responseMimeType": "application/json",
                "responseJsonSchema": {
                    "type": "object",
                    "properties": {"heard": {"type": "string"},
                                   "candidate": {"type": "string", "enum": [*options, "none"]}},
                    "required": ["heard", "candidate"], "additionalProperties": False,
                },
            },
        }
        started = time.monotonic()
        reply = self.post(ENDPOINT, payload, self.key, self.timeout)
        elapsed = round((time.monotonic() - started) * 1000)
        try:
            candidate = reply["candidates"][0]
            if candidate["finishReason"] != "STOP":
                raise ValueError("응답 미완료")
            result = json.loads("".join(part.get("text", "") for part in candidate["content"]["parts"]
                                        if not part.get("thought")))
            selected = result["candidate"]
            if not isinstance(selected, str) or selected not in (*options, "none"):
                raise ValueError("후보 범위 밖")
            heard = result["heard"]
            if not isinstance(heard, str):
                raise ValueError("발화 응답 형식 오류")
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ValueError("Gemini Flash-Lite의 검색 응답을 읽을 수 없습니다.") from None
        page = options.get(selected)
        return page, {"stage": "system2", "model": reply.get("modelVersion", MODEL), "ms": elapsed,
                      "heard": heard, "page": page}


def find_slide_by_content(context, request):
    if not request.text.strip():
        return ToolOutcome(False, "찾을 슬라이드의 내용을 입력하세요.")
    index = context.presentation.index
    candidates = {**index.catalog, **index.candidates(request.text)}
    if not candidates:
        return ToolOutcome(False, "자료에서 관련 슬라이드 후보를 찾지 못했습니다.")

    details = {"candidates": list(candidates)}
    try:
        page, call = context.choose_slide(request.text, candidates)
        details["raw_calls"] = [call]
        if page is None:
            return ToolOutcome(False, "후보에 요청한 내용이 없습니다.", details=details)
        if not valid_value("page", page, request.page_count) or page not in candidates:
            return ToolOutcome(False, "검색 모델이 후보 범위 밖 페이지를 골랐습니다.", details=details)
        context.send_keys(page, True)
    except (OSError, ValueError) as error:
        return ToolOutcome(False, str(error), details=details)
    return ToolOutcome(True, f"검색한 {page}쪽으로 이동합니다.", page, details)


TOOLS = [
    ToolSpec(9, "find_slide_by_content", "주제, 제목, 본문, 그림 등의 단서로 슬라이드 찾기",
             "system2", None, True, find_slide_by_content),
]
