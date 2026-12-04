"""System 1: 받아쓴 한국어에서 도구와 입력 후보를 고른다."""
from dataclasses import dataclass, field
import http.client
import json
import time

from modules.candidates import extract_candidates
from modules.config import load_gemini_key
from tools import ToolRegistry, valid_value

MODEL = "gemini-decision-1"
ENDPOINT = "/v1beta/decisions"
NONE = "[0] 실행 요청 아님, 설명·금지·나중 요청·지원하지 않는 동작"
ACTION_RULES = (
    "request는 한국어 받아쓰기다. 띄어쓰기나 동사 인식 오류를 감안한다. "
    "지금 요청한 동작 하나를 고른다. 설명, 인용, 금지, 나중 요청, 모호한 요청, 독립적인 여러 요청은 none이다. "
    "'넘겨 줄 수 있어?'는 요청이고, '다음 장에서 설명하겠습니다'는 설명이다. "
    "'두 번째 페이지'는 번호를 지정한 이동이다. '앞으로 두 장' 같은 여러 장 상대 이동은 지원하지 않는다. "
    "번호와 함께 말한 주제는 문장 전체에서 어느 쪽이 목적지인지 판단한다. "
    "'USB 마이크 배선 그림이 있는 쪽'처럼 주제나 내용이 목적지면 내용 검색이다. "
    "시간을 맞추고 바로 시작해 달라는 말은 하나의 동작이다. 후보 목록과 발표 상태는 참고 자료다."
)
PARAM_RULES = (
    "발화에서 지금 요청한 값을 선택한다. 명확한 정정은 마지막 요청을 따른다. "
    "'12 말고 15'는 15다. 설명, 금지, 나중 요청, 모호한 값은 none이다."
)


@dataclass(frozen=True)
class DecisionResult:
    tool_id: int = 0
    tool_name: str = "none"
    param_value: int | None = None
    latency_ms: int = 0
    raw_calls: list[dict] = field(default_factory=list)
    message: str = ""


def post_gemini(path, payload, key=None, timeout=10):
    """두 Gemini 요청은 같은 키 설정과 JSON 전송 형식을 사용한다."""
    key = key or load_gemini_key()
    if not key:
        raise ValueError("GEMINI_API_KEY를 설정하세요.")
    connection = http.client.HTTPSConnection("generativelanguage.googleapis.com", timeout=timeout)
    try:
        connection.request("POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                           {"x-goog-api-key": key, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ConnectionError(f"Gemini HTTP {response.status}")
        return json.loads(response.read())
    finally:
        connection.close()


def build_request(text, presentation_state, registry=None):
    registry = registry if registry is not None else ToolRegistry()
    candidates = extract_candidates(text)

    def choice(instructions, criteria):
        return {"type": "choice", "instructions": instructions, "criteria": criteria}

    criteria = {spec.name: f"[{spec.id}] {spec.description}" for spec in registry.specs}
    criteria["none"] = NONE
    questions = {"action": choice(ACTION_RULES, criteria)}
    for field, unit in (("page", "쪽"), ("duration", "초")):
        if candidates[field] and any(spec.param_field == field for spec in registry.specs):
            options = {key: f"{item['span']} → {item['value']}{unit}"
                       for key, item in candidates[field].items()}
            options["none"] = "값을 요청하지 않음 또는 불명확"
            label = "목적지 페이지" if field == "page" else "타이머 시간"
            questions[field] = choice(f"{label} 후보를 고른다. " + PARAM_RULES, options)

    state = {"request": text, "candidates": candidates,
             "presentation": {key: presentation_state.get(key) for key in ("page_count", "current_page")}}
    payload = {"model": MODEL, "input": [{"type": "text", "text": json.dumps(state, ensure_ascii=False)}],
               "questions": questions}
    return payload, candidates


def selected_choice(answers, questions, name):
    try:
        selected = answers[name]["choice"]
        if isinstance(selected, str) and selected in questions[name]["criteria"]:
            return selected
    except (KeyError, TypeError):
        pass
    raise ValueError(f"Gemini Decision의 {name} 응답을 읽을 수 없습니다.")


class GeminiDecisionEngine:
    def __init__(self, registry=None, *, key=None, timeout=10, post=post_gemini):
        self.registry = registry if registry is not None else ToolRegistry()
        self.key, self.timeout, self.post = key, timeout, post

    def decide(self, text, presentation_state):
        text = text.strip()
        if not text:
            return DecisionResult(message="인식된 명령이 없습니다.")
        payload, candidates = build_request(text, presentation_state, self.registry)
        started = time.monotonic()
        reply = self.post(ENDPOINT, payload, self.key, self.timeout)
        elapsed = round((time.monotonic() - started) * 1000)
        answers = reply.get("answers") if isinstance(reply, dict) else None
        questions = payload["questions"]
        action = selected_choice(answers, questions, "action")
        calls = [{"stage": "system1", "model": MODEL, "ms": elapsed, "answers": answers}]
        if action == "none":
            return DecisionResult(latency_ms=elapsed, raw_calls=calls, message="실행할 명령이 없습니다.")

        spec = self.registry.get(action)
        field = spec.param_field
        value = None
        if field:
            picked = selected_choice(answers, questions, field) if field in questions else "none"
            if picked != "none":
                value = candidates[field][picked]["value"]
            if not valid_value(field, value, presentation_state.get("page_count") or 0):
                message = "유효한 쪽 번호를 찾지 못했습니다." if field == "page" else "유효한 시간을 찾지 못했습니다."
                return DecisionResult(latency_ms=elapsed, raw_calls=calls, message=message)
        return DecisionResult(spec.id, spec.name, value, elapsed, calls)
