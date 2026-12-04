import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decision import ENDPOINT, GeminiDecisionEngine, build_request
from modules.presentation import SlideIndex
from modules.timer_core import PresentationTimer
from tools import ToolContext, ToolOutcome, ToolRegistry, ToolRequest, ToolSpec
from tools.slide_search import ENDPOINT as FLASH_ENDPOINT, FlashSlideSelector


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.keys = Mock()
        self.choose = Mock(return_value=(2, {"stage": "system2", "ms": 4}))
        self.timer = PresentationTimer()
        index = SlideIndex({1: "개요", 2: "USB Audio", 3: "마무리"})
        self.context = ToolContext(SimpleNamespace(index=index), self.timer, self.keys, self.choose)

    def execute(self, name, value=None, text="", page=1):
        return self.registry.execute(self.context, ToolRequest(name, value, text, page, 3))

    def test_metadata_and_automatic_prompt_registration(self):
        specs = self.registry.list_specs()
        by_id = {spec["id"]: spec for spec in specs}
        self.assertTrue(set(range(1, 16)) <= by_id.keys())
        self.assertEqual(by_id[9]["kind"], "system2")
        json.dumps(specs)

        handler = Mock(return_value=ToolOutcome(True, "완료"))
        extra = ToolSpec(16, "extra", "새 도구", "code", None, False, handler)
        plugin = SimpleNamespace(TOOLS=[extra])
        with patch("tools.iter_modules", return_value=[SimpleNamespace(name="example")]), \
                patch("tools.import_module", return_value=plugin):
            registry = ToolRegistry()
        self.assertIs(registry.get(16), extra)
        self.assertTrue(registry.execute(self.context, ToolRequest("extra")).ok)
        handler.assert_called_once()
        payload, _ = build_request("실행해", {}, registry)
        self.assertEqual(payload["questions"]["action"]["criteria"]["extra"], "[16] 새 도구")

    def test_duplicate_registration_is_rejected(self):
        spec = self.registry.specs[0]
        with self.assertRaises(ValueError):
            ToolRegistry([spec, spec])

    def test_navigation_and_view_tools_send_shortcuts(self):
        commands = {"next_slide": ("NEXT", True), "previous_slide": ("PREVIOUS", True),
                    "first_slide": (1, True), "last_slide": (3, True), "go_to_page": (2, True),
                    "fullscreen": ("FULLSCREEN", False), "zoom_in": ("ZOOM_IN", False),
                    "zoom_out": ("ZOOM_OUT", False)}
        for name, expected in commands.items():
            with self.subTest(name=name):
                self.assertTrue(self.execute(name, 2 if name == "go_to_page" else None).ok)
                self.keys.assert_called_with(*expected)
        self.assertEqual(self.keys.call_count, len(commands))

    def test_pdf_and_parameter_validation(self):
        for value in (None, True, "2", 0, 4):
            with self.subTest(value=value):
                self.assertFalse(self.execute("go_to_page", value).ok)
        self.assertFalse(self.execute("zoom_in", page=None).ok)
        self.assertFalse(self.execute("set_timer", 7201).ok)
        self.assertFalse(self.execute("unknown").ok)
        self.keys.assert_not_called()

    def test_all_timer_tools(self):
        def state_of(name, value=None):
            return self.execute(name, value, page=None).details["timer"]["state"]

        self.assertEqual(state_of("set_timer", 60), "PAUSED")
        self.assertEqual(state_of("start_timer"), "RUNNING")
        self.assertEqual(state_of("pause_timer"), "PAUSED")
        self.assertEqual(state_of("timer_status"), "PAUSED")
        self.assertEqual(state_of("set_start_timer", 30), "RUNNING")
        self.assertEqual(state_of("reset_timer"), "IDLE")
        self.keys.assert_not_called()

    def test_system2_selects_only_candidate_pages(self):
        outcome = self.execute("find_slide_by_content", text="USB 마이크 부분 보여 줘")
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.value, 2)
        self.assertEqual(outcome.details["raw_calls"][0]["stage"], "system2")
        self.assertEqual(self.choose.call_args.args[1], self.context.presentation.index.catalog)
        self.keys.assert_called_once_with(2, True)
        self.keys.reset_mock()
        for page in (None, True, 4):
            self.choose.return_value = (page, {})
            self.assertFalse(self.execute("find_slide_by_content", text="USB").ok)
        self.keys.assert_not_called()


    def test_system2_overlays_matching_body_on_short_catalog(self):
        topic = "hrtimer 마감 예약"
        index = SlideIndex({1: "개요", 2: f"타이머\n개념\n도식\n{topic}", 3: "마무리"})
        self.context.presentation.index = index
        self.assertNotIn(topic, index.catalog[2])
        self.assertTrue(self.execute("find_slide_by_content", text="hrtimer 나오는 쪽").ok)
        candidates = self.choose.call_args.args[1]
        self.assertIn(topic, candidates[2])
        self.assertEqual(candidates[1], index.catalog[1])
        self.assertEqual(candidates[3], index.catalog[3])


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.state = {"page_count": 20, "current_page": 2}
        self.post = Mock()
        self.engine = GeminiDecisionEngine(self.registry, post=self.post)

    def reply(self, **choices):
        self.post.return_value = {"answers": {name: {"choice": choice, "confidence": .9}
                                              for name, choice in choices.items()}}

    def test_request_contains_registered_tool_ids_and_transcript(self):
        self.reply(action="go_to_page", page="p0")
        result = self.engine.decide("열두 쪽으로 가 줘", self.state)
        self.assertEqual((result.tool_id, result.tool_name, result.param_value), (5, "go_to_page", 12))
        endpoint, payload, _, _ = self.post.call_args.args
        self.assertEqual(endpoint, ENDPOINT)
        self.assertEqual(payload["model"], "gemini-decision-1")
        criteria = payload["questions"]["action"]["criteria"]
        self.assertEqual(criteria, {
            **{s.name: f"[{s.id}] {s.description}" for s in self.registry.specs},
            "none": "[0] 실행 요청 아님, 설명·금지·나중 요청·지원하지 않는 동작",
        })
        request = json.loads(payload["input"][0]["text"])
        self.assertEqual(request["request"], "열두 쪽으로 가 줘")
        self.assertEqual(request["presentation"], self.state)
        self.assertEqual(result.raw_calls[0]["answers"]["action"]["confidence"], .9)

    def test_duration_and_irrelevant_answers(self):
        self.reply(action="set_start_timer", duration="t0")
        result = self.engine.decide("1분 30초 맞추고 시작", self.state)
        self.assertEqual((result.tool_id, result.param_value), (11, 90))
        self.reply(action="none")
        self.assertEqual(self.engine.decide("12쪽에 그림이 있어요", self.state).tool_id, 0)

    def test_no_command_when_parameter_is_missing_or_out_of_range(self):
        self.reply(action="go_to_page", page="p0")
        self.assertEqual(self.engine.decide("21쪽", self.state).tool_id, 0)
        self.reply(action="set_timer")
        self.assertEqual(self.engine.decide("타이머 설정", self.state).tool_id, 0)

    def test_rejects_unoffered_choice_and_skips_empty_input(self):
        self.reply(action="unknown")
        with self.assertRaisesRegex(ValueError, "action"):
            self.engine.decide("다음 장", self.state)
        self.post.reset_mock()
        self.assertEqual(self.engine.decide(" ", self.state).tool_id, 0)
        self.post.assert_not_called()


class FlashTests(unittest.TestCase):
    def test_json_schema_and_selected_candidate(self):
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"thought": True, "text": "hidden"}, {"text": '{"heard":"USB","candidate":"p3"}'}
        ]}}]}
        post = Mock(return_value=response)
        page, call = FlashSlideSelector(key="test", post=post).choose_slide("USB 쪽", {3: "USB", 8: "GPIO"})
        self.assertEqual((page, call["heard"]), (3, "USB"))
        path, payload, key, _ = post.call_args.args
        self.assertEqual((path, key), (FLASH_ENDPOINT, "test"))
        schema = payload["generationConfig"]["responseJsonSchema"]
        self.assertEqual(schema["properties"]["candidate"]["enum"], ["p3", "p8", "none"])
        with self.assertRaises(ValueError):
            FlashSlideSelector(post=post).choose_slide("USB 쪽", {8: "GPIO"})

    def test_common_http_transport_uses_header(self):
        from decision import post_gemini

        with patch("decision.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value.status = 200
            connection.getresponse.return_value.read.return_value = b'{"ok": true}'
            self.assertEqual(post_gemini(ENDPOINT, {"request": "다음 장"}, "test-key"), {"ok": True})
        method, path, payload, headers = connection.request.call_args.args
        self.assertEqual((method, path), ("POST", ENDPOINT))
        self.assertEqual(json.loads(payload)["request"], "다음 장")
        self.assertEqual(headers["x-goog-api-key"], "test-key")
        connection.close.assert_called_once()
