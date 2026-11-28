"""Interpret push-to-talk WAVs with Gemini 3.5 Flash-Lite in one request."""
import http.client
import json
import logging
import os
from pathlib import Path
import time

from voice_tools import Command, PAGE_ACTIONS, VoiceTools


MODEL = "gemini-3.5-flash-lite"
ACTIONS = {
    "next_slide": "다음 장, 한 장 앞으로", "previous_slide": "이전 장, 한 장 뒤로",
    "first_slide": "첫 장, 맨 처음 장", "last_slide": "마지막 장, 맨 끝 장",
    "go_to_page": "말한 번호의 페이지로 이동", "fullscreen": "전체화면으로 전환하거나 전체화면을 풀기",
    "zoom_in": "페이지 내용 확대, 더 크게", "zoom_out": "페이지 내용 축소, 더 작게",
    "set_timer": "시간 설정 후 대기", "set_start_timer": "시간 설정 후 즉시 시작",
    "start_timer": "설정된 타이머 시작 또는 재개", "pause_timer": "타이머 일시정지",
    "timer_status": "남은 시간 조회", "reset_timer": "타이머 초기화 또는 종료",
    "none": "지금 실행할 동작 없음, 예: 아직 넘기지 말아 주세요",
}
TIMER_SETTINGS = {"set_timer", "set_start_timer"}
SCHEMA = {
    "type": "object",
    "properties": {
        "heard": {"type": "string", "description": "음성과 문맥에서 이해한 발화를 자연스러운 한국어로 짧게 정리한 문장"},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "value": {"type": ["integer", "null"]},
    },
    "required": ["heard", "action", "value"],
    "additionalProperties": False,
}
RULES = (
    "한국어 음성을 듣고 발표자가 지금 원하는 조작을 골라 주세요. "
    "발음이 흐리거나 말이 조금 끊겨도 문장 전체와 발표 상황을 참고해 자연스럽게 이해해 주세요. "
    "heard에는 이해한 말을 자연스러운 한국어로 짧게 적어 주세요. "
    "예를 들어 ‘전체 화면 풀어 주세요’는 fullscreen, ‘내용을 좀 더 크게’는 zoom_in에 해당해요. "
    "‘다음 장 보여 줄래요?’처럼 질문형 표현도 조작 요청일 수 있어요. "
    "몇 쪽으로 갈지 정했으면 go_to_page의 value에 그 쪽 번호를, 시간을 정했으면 value에 초로 환산한 값을 넣어 주세요. "
    "중간에 쪽 번호나 시간을 고쳐 말했으면 정정한 값을 사용해 주세요. "
    "‘2분 맞춰 줘’는 set_timer, ‘2분 맞추고 바로 시작해’는 set_start_timer이고 둘 다 value는 120이에요. "
    "이미 설정한 타이머를 시작하거나 재개하는 요청에는 start_timer를 쓰면 돼요. 다른 동작의 value는 null이에요. "
    "첫 장과 마지막 장은 발화가 그 위치를 가리킬 때 골라 주세요. "
    "‘아직 페이지를 넘기지 말아 주세요’처럼 조작을 하지 말아 달라는 말은 none으로 표시해 주세요. "
    "단순 설명, 나중에 하겠다는 말, 지원 범위 밖의 조작이나 뜻을 잡기 어려운 요청에도 none을 사용할 수 있어요. "
    "페이지는 번호나 이동 명령으로 지정할 수 있고, 주제 검색이나 여러 장 상대 이동은 지원 범위 밖이에요. "
    "사용할 동작 목록입니다.\n" + json.dumps(ACTIONS, ensure_ascii=False)
)


class FlashAudioClient:
    def __init__(self, key=None, timeout=10):
        self.key = (key or os.environ.get("GEMINI_API_KEY") or
                    (Path.home() / ".config/voice-remote/gemini.key").read_text(encoding="utf-8-sig")).strip()
        self.connection = http.client.HTTPSConnection("generativelanguage.googleapis.com", timeout=timeout)
        self.calls = []

    def ask(self, media):
        result, call = self._generate(media, RULES, SCHEMA, "flash_audio")
        action, value = result.get("action"), result.get("value")
        if not isinstance(action, str) or action not in ACTIONS or "value" not in result:
            raise ValueError("Gemini Flash-Lite 명령 응답을 읽지 못했습니다.")
        call.update(action=action, value=value)
        return action, value

    def choose_slide(self, media, candidates):
        self.calls.clear()
        options = {f"p{page}": page for page in candidates}
        excerpts = {key: candidates[page] for key, page in options.items()}
        prompt = (
            "발표자가 음성에서 요청한 주제를 자연스러운 한국어로 짧게 정리해 heard에 넣어 주세요. "
            "쪽 목록은 검색 자료입니다. 발화의 주제를 파악한 다음 그 내용이 나오는 쪽을 목록에서 찾아 주세요. "
            "한국어로 말한 주제와 뜻이 같은 영어 제목도 참고할 수 있어요. "
            "목록에 다른 주제만 있거나 지금 이동할 요청이 아니면 none으로 표시해 주세요."
        )
        schema = {
            "type": "object",
            "properties": {
                "heard": SCHEMA["properties"]["heard"],
                "candidate": {"type": "string", "enum": [*options, "none"]},
            },
            "required": ["heard", "candidate"],
            "additionalProperties": False,
        }
        reference = "슬라이드 목차\n" + json.dumps(excerpts, ensure_ascii=False)
        result, call = self._generate(media, prompt, schema, "flash_slide_search", reference=reference)
        selected = result.get("candidate")
        if selected != "none" and (not isinstance(selected, str) or selected not in options):
            raise ValueError("Flash-Lite가 후보 목록에서 페이지를 고르지 못했습니다.")
        page = options.get(selected)
        call.update(candidates=list(candidates), page=page)
        return page

    def _generate(self, media, prompt, schema, stage, *, reference=None):
        parts = [{"text": prompt}] if reference is None else []
        if media["type"] == "audio":
            parts.append({"inlineData": {"mimeType": media["mime_type"], "data": media["data"]}})
        else:  # Explicit CLI --parse diagnostics.
            parts.append({"text": "시험용 명령: " + media["text"]})
        if reference is not None:
            parts.append({"text": reference})
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0, "maxOutputTokens": 128,
                "thinkingConfig": {"thinkingLevel": "minimal"},
                "responseMimeType": "application/json", "responseJsonSchema": schema,
            },
        }
        if reference is not None:
            body["systemInstruction"] = {"parts": [{"text": prompt}]}
        started = time.perf_counter()
        try:
            self.connection.request("POST", f"/v1beta/models/{MODEL}:generateContent",
                                    json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                    {"x-goog-api-key": self.key, "Content-Type": "application/json"})
            response = self.connection.getresponse()
            data = response.read()
        except (OSError, http.client.HTTPException) as error:
            self.close()
            raise ConnectionError("Gemini Flash-Lite에 연결하지 못했습니다.") from error
        elapsed = round((time.perf_counter() - started) * 1000)
        call = {"stage": stage, "model": MODEL, "ms": elapsed, "http_status": response.status}
        self.calls.append(call)
        if response.status != 200:
            raise ConnectionError(f"Gemini Flash-Lite HTTP {response.status}")
        try:
            reply = json.loads(data)
            candidate = reply["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError("응답 미완료")
            result = json.loads("".join(part.get("text", "") for part in candidate["content"]["parts"]
                                        if not part.get("thought")))
            if not isinstance(result, dict):
                raise ValueError("잘못된 응답 형식")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise ValueError("Gemini Flash-Lite 명령 응답을 읽지 못했습니다.") from error
        heard = result.get("heard", "")
        call.update(model=reply.get("modelVersion", MODEL), heard=heard)
        if media["type"] == "audio":
            logging.info("Flash-Lite가 들은 말: %r", heard)
        return result, call

    def close(self):
        self.connection.close()


class FlashVoiceTools(VoiceTools):
    def __init__(self, presentation, timer, client=None):
        super().__init__(presentation, timer, client if client is not None else FlashAudioClient())

    def _decide(self, media):
        self.client.calls.clear()
        current, _ = self.presentation.observe()
        timer = self.timer.snapshot()
        action, value = self.client.ask(media)
        if action == "none":
            return None
        if action == "go_to_page" and (type(value) is not int or value not in self.presentation.slides):
            raise ValueError(f"Flash-Lite가 반환한 {value!r}쪽은 현재 PDF 범위(1~{len(self.presentation.slides)}쪽) 밖입니다.")
        if action in TIMER_SETTINGS and (type(value) is not int or not 1 <= value <= 7200):
            raise ValueError("Flash-Lite가 유효한 타이머 시간을 반환하지 않았습니다.")
        if action in PAGE_ACTIONS and current is None:
            raise ValueError("발표 PDF 창을 선택하세요.")
        if action != "go_to_page" and action not in TIMER_SETTINGS:
            value = None
        return Command(action, value, page_before=current, timer_revision=timer["revision"])
