"""Offline checks for the Gemini audio benchmark request and scoring contract."""

import base64
import json
from pathlib import Path
import unittest

import benchmark


class BenchmarkContractTests(unittest.TestCase):
    context = {"page_count": 30, "current_page": 4, "recent_pages": [3, 4]}

    def test_both_requests_contain_only_audio_and_allowed_context(self):
        directory = Path(__file__).parent
        cases = json.loads((directory / "cases.json").read_text(encoding="utf-8-sig"))
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assert_request_contract(case, (directory / case["wav"]).read_bytes())

    def assert_request_contract(self, case, audio):
        encoded = base64.b64encode(audio).decode()
        for mode in ("decisions", "flash"):
            with self.subTest(mode=mode):
                url, body = benchmark.build_request(mode, encoded, case["context"])
                self.assertTrue(url.startswith(benchmark.BASE + "/"))
                if mode == "decisions":
                    text, media = body["input"]
                    self.assertEqual(media["mime_type"], "audio/wav")
                    self.assertEqual(media["type"], "audio")
                else:
                    text, media = body["contents"][0]["parts"]
                    media = media["inlineData"]
                    self.assertEqual(media["mimeType"], "audio/wav")
                    self.assertEqual(body["generationConfig"]["responseJsonSchema"], benchmark.SCHEMA)
                context_text = text["text"].split("context=", 1)[1].split("\n", 1)[0]
                self.assertEqual(json.loads(context_text), case["context"])
                self.assertEqual(base64.b64decode(media["data"]), audio)
                serialized = json.dumps(body, ensure_ascii=False)
                for field in ("text", "transcript", "spoken"):
                    if case.get(field):
                        self.assertNotIn(case[field], serialized)
                self.assertNotIn('"expected":', serialized)

    def test_unavailable_mode_and_invalid_actions_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown mode"):
            benchmark.build_request("unsupported", "", self.context)
        for raw in ([], {}, {"action": "NEXT_TWO"}):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "invalid action"):
                benchmark.normalize(raw, self.context)

    def test_pages_are_integers_in_the_current_document(self):
        for page in (None, True, 0, 31, "12", 12.0):
            with self.subTest(page=page), self.assertRaisesRegex(ValueError, "invalid page"):
                benchmark.normalize({"action": "GOTO", "page": page}, self.context)
        for page in (1, 30):
            raw = {"action": "GOTO", "page": page}
            self.assertEqual(benchmark.normalize(raw, self.context), raw)

    def test_timer_duration_units_and_boundaries(self):
        for minutes, seconds in ((0, 0), (120, 1), (121, 0), (1, 60), (-1, 30),
                                 (1, -1), (True, 2), (1, False), ("12", 0), (2, None)):
            with self.subTest(minutes=minutes, seconds=seconds):
                with self.assertRaisesRegex(ValueError, "invalid duration"):
                    raw = {"action": "TIMER_SET", "minutes": minutes, "seconds": seconds}
                    benchmark.normalize(raw, self.context)
        for action, minutes, seconds, expected in (("TIMER_SET", 0, 1, 1),
                                                    ("TIMER_SET_START", 12, 30, 750),
                                                    ("TIMER_SET", 120, 0, 7200)):
            raw = {"action": action, "minutes": minutes, "seconds": seconds}
            self.assertEqual(benchmark.normalize(raw, self.context),
                             {"action": action, "duration_seconds": expected})

    def test_decisions_choices_and_ignored_arguments(self):
        questions = benchmark.decision_questions(self.context)
        self.assertEqual(set(questions), {"action", "page", "minutes", "seconds"})
        for name, max_value, suffix in (("page", 30, "쪽"), ("minutes", 120, "분"),
                                        ("seconds", 59, "초")):
            criteria = questions[name]["criteria"]
            self.assertEqual(criteria[str(max_value)], f"{max_value}{suffix}")
            self.assertIn("UNUSED", criteria)
            self.assertIn("UNCLEAR", criteria)
            self.assertLessEqual(len(criteria), 255)
        answers = {name: {"choice": value} for name, value in
                   {"action": "NEXT", "page": "5", "minutes": "UNUSED", "seconds": "UNCLEAR"}.items()}
        raw, metadata, _ = benchmark.parse_response("decisions", {"answers": answers})
        self.assertEqual(raw, {"action": "NEXT", "page": 5, "minutes": None, "seconds": None})
        self.assertEqual(metadata["page"]["choice"], "5")
        self.assertEqual(benchmark.normalize(raw, self.context), {"action": "NEXT"})

    def test_flash_parser_accepts_completed_json_and_rejects_truncation(self):
        command = {"action": "GOTO", "page": 12, "minutes": None, "seconds": None}
        candidate = {"finishReason": "STOP", "content": {"parts": [
            {"thought": True, "text": "internal"}, {"text": json.dumps(command)},
        ]}}
        raw, metadata, _ = benchmark.parse_response("flash", {"candidates": [candidate]})
        self.assertEqual(raw, command)
        self.assertEqual(metadata["finish_reason"], "STOP")
        candidate["finishReason"] = "MAX_TOKENS"
        with self.assertRaisesRegex(ValueError, "incomplete generation"):
            benchmark.parse_response("flash", {"candidates": [candidate]})

    def test_rate_limit_retains_retry_delay_without_the_error_body(self):
        def rate_limit(request):
            return benchmark.httpx.Response(429, json={"error": {
                "message": "private diagnostic omitted from results",
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "8s"}],
            }})

        transport = benchmark.httpx.MockTransport(rate_limit)
        with benchmark.httpx.Client(transport=transport) as client:
            row = benchmark.invoke(client, "decisions", "", self.context, "gemini-3.5-flash-lite")
        self.assertEqual(row["error"], "HTTP 429")
        self.assertEqual(row["error_kind"], "http")
        self.assertEqual(row["retry_delay"], "8s")
        self.assertNotIn("private diagnostic", json.dumps(row))

    def test_validation_failure_preserves_model_output_for_diagnosis(self):
        def malformed_answer(request):
            return benchmark.httpx.Response(200, json={"answers": {
                "action": {"choice": "GOTO", "confidence": 0.9},
                "page": {"choice": "0", "confidence": 0.6},
            }, "usage": {"total_input_tokens": 21}})

        transport = benchmark.httpx.MockTransport(malformed_answer)
        with benchmark.httpx.Client(transport=transport) as client:
            row = benchmark.invoke(client, "decisions", "", self.context, "gemini-3.5-flash-lite")
        self.assertEqual(row["error_kind"], "validation")
        self.assertIsNone(row["result"])
        self.assertEqual(row["raw"]["page"], 0)
        self.assertEqual(row["metadata"]["page"]["confidence"], 0.6)
        self.assertEqual(row["usage"]["total_input_tokens"], 21)


if __name__ == "__main__":
    unittest.main()
