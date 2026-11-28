"""Route STT text through a decision model and use Flash-Lite for content search."""
import http.client
import json
import logging
import os
from pathlib import Path
import time

from flash_audio import FlashAudioClient
from slide_search import SlideIndex
from text_candidates import extract_candidates
from voice_tools import Command, DecisionsClient, PAGE_ACTIONS, VoiceTools, audio_input, choice

ACTIONS = {
    "next_slide": "다음 슬라이드 한 장, 앞으로 한 장",
    "previous_slide": "이전 슬라이드 한 장, 직전 슬라이드, 방금 보던 장으로 돌아가기, 뒤로 한 장",
    "first_slide": "첫 슬라이드", "last_slide": "마지막 슬라이드",
    "fullscreen": "전체화면 전환", "zoom_in": "화면 확대", "zoom_out": "화면 축소",
    "go_to_page": "번호로 지정한 슬라이드 이동",
    "find_slide_by_content": "번호 대신 주제, 제목, 본문, 그림 등의 단서로 슬라이드 찾기",
    "set_timer": "시간을 지정해 타이머 설정하고 대기",
    "set_start_timer": "시간을 지정해 타이머 설정하고 바로 시작",
    "start_timer": "시간을 새로 지정하지 않고 타이머 시작 또는 재개",
    "pause_timer": "타이머 잠깐 멈춤", "timer_status": "타이머 남은 시간 조회",
    "reset_timer": "타이머 초기화 또는 종료",
    "none": "설명, 금지, 나중의 요청, 지원하지 않는 요청",
}
RULES = (
    "request는 한국어 음성을 받아쓴 현재 사용자 요청이다. 띄어쓰기와 동사 인식 오류를 감안해 의도를 판단한다. "
    "지금 요청한 발표 리모컨 동작 하나를 고른다. 설명·인용·금지·나중에 할 일은 none. "
    "'다음 장 띄워 줘'는 next_slide, '넘겨 줄 수 있어?'도 조작 요청이다. "
    "'12쪽에 그래프가 있어요'는 설명으로 none. '아직 넘기지 마'와 '나중에 다음 장 가자'도 none. "
    "'2분 맞추고 바로 시작'은 하나의 set_start_timer다. '타이머 잠깐 멈춰'는 pause_timer다. "
    "독립적인 여러 동작을 함께 요구하면 none. "
    "'USB 마이크 배선 그림이 있는 쪽 보여 줘'처럼 내용이 목적지면 find_slide_by_content다. "
    "번호로 목적지를 지정하면 go_to_page다. '두 번째 페이지'는 2쪽 이동이며 next_slide가 아니다. "
    "'앞으로 두 장'처럼 여러 장 상대 이동은 지원하지 않아 none이다. "
    "'다음 장에서 예산을 설명하겠습니다'는 설명이고 none이다. "
    "'발표 시간은 12분 정도 걸립니다'도 시간에 대한 설명이며 타이머 설정 요청이 아니므로 none이다. "
    "'두 쪽하고 12쪽 중 어디였지?'처럼 목적지를 묻거나 '11쪽 아니면 21쪽이었던 것 같아'처럼 "
    "기억을 더듬는 말도 none이다. 후보 목록 자체는 실행 요청이 아니다."
)


def build_request(text, page_count, current_page):
    candidates = extract_candidates(text)
    state = {"request": text, "presentation": {"page_count": page_count, "current_page": current_page},
             "candidates": candidates}
    questions = {"action": choice(RULES, ACTIONS)}
    for name, unit in (("page", "쪽"), ("duration", "초")):
        values = candidates[name]
        if values:
            questions[name] = choice(
                f"request에서 지금 요청한 {'목적지 페이지' if name == 'page' else '설정할 시간'} 후보를 선택한다. "
                "명확한 정정은 마지막 요청을 따른다. '12 말고 15'는 15다. "
                "설명·금지·나중의 요청이거나 해당 값을 요청하지 않았다면 none. "
                "한국어 숫자와 단위의 계산 결과는 후보에 제공되어 있다.",
                {**{key: f"{c['span']} → {c['value']}{unit}" for key, c in values.items()},
                 "none": "해당 후보를 요청하지 않음 또는 불명확"})
    return state, questions


class JevClient:
    def __init__(self, key=None, timeout=10):
        self.key = key or os.environ.get("OPENROUTER_API_KEY") or (
            Path.home() / ".config/voice-remote/openrouter.key").read_text(encoding="utf-8-sig").strip()
        self.connection = http.client.HTTPSConnection("openrouter.ai", timeout=timeout)
        self.calls = []

    def ask(self, state, questions):
        self.calls.clear()
        started = time.perf_counter()
        body = {"model": "~typesafe/jev-latest", "state": state, "questions": questions}
        try:
            self.connection.request("POST", "/api/alpha/decisions", json.dumps(body, ensure_ascii=False).encode(),
                                    {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
            response = self.connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise ConnectionError(f"Jev HTTP {response.status}")
            reply = json.loads(data)
            answers = reply['answers']
            self.calls.append({"stage": "text_jev", "ms": round((time.perf_counter()-started)*1000, 3),
                               "model": reply.get('model'), "answers": answers})
            return answers
        except Exception:
            self.connection.close()
            raise

    def close(self):
        self.connection.close()


class GeminiTextClient:
    def __init__(self):
        # Jev records confidence without using it as an execution threshold.
        self.transport = DecisionsClient(min_confidence=None)
        self.calls = self.transport.calls

    def ask(self, state, questions):
        media = {"type": "text", "text": json.dumps(state, ensure_ascii=False)}
        result = self.transport.ask("text_gemini_decisions", media, None, questions)
        return {name: {"choice": selected} for name, selected in result.items()}

    def close(self):
        self.transport.close()


class TextVoiceTools(VoiceTools):
    def __init__(self, presentation, timer, recognizer=None, client=None, search_client=None):
        super().__init__(presentation, timer, client or JevClient())
        self.recognizer = recognizer
        self.trace = {}
        self.slide_index = SlideIndex(presentation.slides)
        self.search_client = search_client

    def decide(self, path):
        if self.recognizer is None:
            raise ValueError("WAV 처리는 STT 모델이 필요합니다.")
        started = time.perf_counter()
        text = self.recognizer.recognize(path)
        logging.info("STT result=%r", text)
        stt_ms = (time.perf_counter()-started)*1000
        command = self.decide_text(text, audio_path=path)
        self.trace['stt_ms'] = round(stt_ms, 3)
        return command

    def decide_text(self, text, audio_path=None):
        self.client.calls.clear()
        self.trace = {"transcript": text}
        if not text.strip():
            return None
        current, _ = self.presentation.observe()
        snapshot = self.timer.snapshot()
        state, questions = build_request(text, len(self.presentation.slides), current)
        self.trace['candidates'] = state['candidates']
        answers = self.client.ask(state, questions)

        def selected(name):
            answer = answers.get(name, {}).get('choice')
            if answer not in questions[name]['criteria']:
                raise ValueError(f"{name}: 잘못된 선택 응답")
            return answer

        action = selected('action')
        if action == 'none':
            return None
        if action == 'find_slide_by_content':
            return self.find_slide_by_content(text, audio_path, current)
        value = None
        field = 'page' if action == 'go_to_page' else 'duration' if action in ('set_timer', 'set_start_timer') else None
        if field:
            if field not in questions:
                return None
            candidate = selected(field)
            if candidate == 'none':
                return None
            value = state['candidates'][field][candidate]['value']
            if field == 'page' and value not in self.presentation.slides:
                return None
            if field == 'duration' and not 1 <= value <= 7200:
                return None
        if action in PAGE_ACTIONS and current is None:
            raise ValueError("발표 PDF 창을 선택하세요.")
        return Command(action, value, page_before=current, timer_revision=snapshot['revision'])

    def find_slide_by_content(self, text, audio_path, current):
        if current is None:
            raise ValueError("발표 PDF 창을 선택하세요.")
        started = time.perf_counter()
        catalog = self.slide_index.catalog
        candidates = catalog or self.slide_index.candidates(text)
        pages = list(candidates)
        mode = "slide_search_catalog" if catalog else "slide_search_index"
        self.client.calls.append({"stage": mode, "ms": round((time.perf_counter() - started) * 1000, 3),
                                  "candidates": pages})
        if not pages:
            logging.info("내용 검색: 발표 자료에서 관련 쪽을 찾지 못했습니다.")
            return None
        if catalog:
            logging.info("내용 검색: %d쪽의 짧은 목차로 원음 비교", len(pages))
        else:
            logging.info("내용 검색 후보: %s쪽", ", ".join(map(str, pages)))
        if self.search_client is None:
            self.search_client = FlashAudioClient()
        media = audio_input(audio_path) if audio_path is not None else {"type": "text", "text": text}
        try:
            page = self.search_client.choose_slide(media, candidates)
        finally:
            self.client.calls.extend(self.search_client.calls)
        if page is None:
            logging.info("내용 검색: 후보에서 요청한 내용을 찾지 못했습니다.")
            return None
        return Command("go_to_page", page, page_before=current)

    def close(self):
        super().close()
        if self.search_client is not None:
            self.search_client.close()
