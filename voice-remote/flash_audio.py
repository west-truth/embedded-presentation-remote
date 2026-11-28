"""Interpret push-to-talk WAVs with Gemini 3.5 Flash-Lite in one request."""
import http.client
import json
import os
from pathlib import Path
import time

from voice_tools import Command, PAGE_ACTIONS, VoiceTools


MODEL = "gemini-3.5-flash-lite"
ACTIONS = {
    "next_slide": "다음 한 장", "previous_slide": "이전 한 장",
    "first_slide": "첫 장", "last_slide": "마지막 장",
    "go_to_page": "번호로 지정한 페이지", "fullscreen": "전체화면 전환",
    "zoom_in": "확대", "zoom_out": "축소",
    "set_timer": "시간 설정 후 대기", "set_start_timer": "시간 설정 후 즉시 시작",
    "start_timer": "설정된 타이머 시작 또는 재개", "pause_timer": "타이머 일시정지",
    "timer_status": "남은 시간 조회", "reset_timer": "타이머 초기화 또는 종료",
    "none": "실행할 명령 없음",
}
TIMER_SETTINGS = {"set_timer", "set_start_timer"}
SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "value": {"type": ["integer", "null"]},
    },
    "required": ["action", "value"],
    "additionalProperties": False,
}
RULES = (
    "첨부 음성을 듣고 지금 요청한 발표 리모컨 동작 하나를 반환한다. "
    "value는 go_to_page에서 1부터 시작하는 쪽 번호, set_timer와 set_start_timer에서 총 초, "
    "나머지 동작에서는 null이다. '이 분'은 120초, '일 분 오 초'는 65초다. "
    "시간을 맞춰 달라는 말만 있으면 set_timer로 설정하고 대기한다. "
    "시간을 지정하며 바로 시작하라고 하면 set_start_timer, 시간 없이 시작 또는 재개만 하면 start_timer다. "
    "페이지 번호나 시간은 발화에서 확인할 수 있어야 한다. 정정하면 마지막으로 명확히 고친 값을 쓴다. "
    "번호는 전체 쪽수 이내, 새 시간은 1~7200초다. 주제나 내용으로 페이지를 찾거나 여러 장을 한꺼번에 "
    "넘기는 것은 지원하지 않는다. 설명, 인용, 금지, 미래에 할 일, 불명확하거나 독립적인 복수 요청은 none이다. "
    "'다음 장 보여 줄래요?'처럼 질문형으로 한 즉시 요청은 실행한다. "
    "허용 동작: " + json.dumps(ACTIONS, ensure_ascii=False)
)


class FlashAudioClient:
    def __init__(self, key=None, timeout=10):
        self.key = (key or os.environ.get("GEMINI_API_KEY") or
                    (Path.home() / ".config/voice-remote/gemini.key").read_text(encoding="utf-8-sig")).strip()
        self.connection = http.client.HTTPSConnection("generativelanguage.googleapis.com", timeout=timeout)
        self.calls = []

    def ask(self, media, page_count):
        parts = [{"text": f"{RULES}\n전체 쪽수: {page_count}"}]
        if media["type"] == "audio":
            parts.append({"inlineData": {"mimeType": media["mime_type"], "data": media["data"]}})
        else:  # Explicit CLI --parse diagnostics.
            parts.append({"text": "시험용 명령: " + media["text"]})
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0, "maxOutputTokens": 128,
                "thinkingConfig": {"thinkingLevel": "minimal"},
                "responseMimeType": "application/json", "responseJsonSchema": SCHEMA,
            },
        }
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
        call = {"stage": "flash_audio", "model": MODEL, "ms": elapsed, "http_status": response.status}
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
            action, value = result["action"], result["value"]
            if action not in ACTIONS:
                raise ValueError("지원하지 않는 동작")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise ValueError("Gemini Flash-Lite 명령 응답을 읽지 못했습니다.") from error
        call.update(model=reply.get("modelVersion", MODEL), action=action, value=value)
        return action, value

    def close(self):
        self.connection.close()


class FlashVoiceTools(VoiceTools):
    def __init__(self, presentation, timer, client=None):
        super().__init__(presentation, timer, client if client is not None else FlashAudioClient())

    def _decide(self, media):
        self.client.calls.clear()
        current, _ = self.presentation.observe()
        timer = self.timer.snapshot()
        action, value = self.client.ask(media, len(self.presentation.slides))
        if action == "none":
            return None
        if action == "go_to_page" and (type(value) is not int or value not in self.presentation.slides):
            raise ValueError("Flash-Lite가 유효한 페이지 번호를 반환하지 않았습니다.")
        if action in TIMER_SETTINGS and (type(value) is not int or not 1 <= value <= 7200):
            raise ValueError("Flash-Lite가 유효한 타이머 시간을 반환하지 않았습니다.")
        if action in PAGE_ACTIONS and current is None:
            raise ValueError("발표 PDF 창을 선택하세요.")
        if action != "go_to_page" and action not in TIMER_SETTINGS:
            value = None
        return Command(action, value, page_before=current, timer_revision=timer["revision"])
