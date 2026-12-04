from concurrent.futures import ThreadPoolExecutor
from errno import EBUSY
import http.client
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decision import DecisionResult
from modules import config, mic_calibrate
from pipeline import VoiceCommandController
from server import UI_DIST, create_server


class ServerTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.home = Path(folder)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, {"GEMINI_API_KEY": ""}))
        self.engine = Mock()
        self.controller = VoiceCommandController(config.Settings(model_dir=self.home / "missing"),
                                                 decision_engine=self.engine)
        self.server = create_server(self.controller, port=0)
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025})
        self.worker.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)
        self.controller.stop()
        self.assertFalse(self.worker.is_alive())

    def connect(self):
        return http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)

    def exchange(self, path, body=None, *, headers=None):
        headers = {} if headers is None else headers
        connection = self.connect()
        try:
            if body is None:
                connection.request("GET", path, headers=headers)
            else:
                connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json", **headers})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def get_json(self, path):
        status, mime, body = self.exchange(path)
        self.assertEqual(status, 200)
        self.assertIn("application/json", mime)
        return json.loads(body)

    def post(self, path, body, expected=200):
        status, mime, response = self.exchange(path, body)
        self.assertEqual(status, expected, response)
        self.assertIn("application/json", mime)
        return json.loads(response)

    def stream(self):
        connection = self.connect()
        self.addCleanup(connection.close)
        connection.request("GET", "/api/events")
        response = connection.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertIn("text/event-stream", response.getheader("Content-Type"))
        self.assertEqual(response.readline(), b": connected\n")
        self.assertEqual(response.readline(), b"\n")
        return response

    def next_event(self, response, name, predicate=lambda _data: True):
        for _ in range(30):
            line = response.readline()
            self.assertTrue(line, f"stream ended before {name}")
            if line != f"event: {name}\n".encode():
                continue
            data = json.loads(response.readline().removeprefix(b"data: "))
            self.assertEqual(response.readline(), b"\n")
            if predicate(data["data"]):
                return data
        self.fail(f"event {name} not received")

    def test_state_and_tools(self):
        state = self.get_json("/api/state")
        self.assertFalse(state["running"])
        self.assertFalse(state["api_key_configured"])
        self.assertFalse(state["stt_model_ready"])
        self.assertEqual(state["calibration"]["status"], "idle")
        self.assertEqual(state["timer_led_pin"], 23)
        self.assertEqual(state["stt_threads"], 4)
        self.assertEqual(self.controller.recognizer.threads, 4)
        self.assertIn("platform", state)
        self.assertEqual(state["driver_status"], {"available": False, "gpio_output": False, "mic_stream_stats": False})
        tools = self.get_json("/api/tools")
        by_id = {tool["id"]: tool for tool in tools}
        self.assertTrue(set(range(1, 16)) <= by_id.keys())
        self.assertEqual(by_id[9]["kind"], "system2")

    def test_state_reports_silero_file_and_cached_load_failure(self):
        project = self.home / "voice-command"
        model = project / "model" / "silero_vad.onnx"
        model.parent.mkdir(parents=True)
        sherpa = SimpleNamespace(VadModelConfig=lambda: SimpleNamespace(silero_vad=SimpleNamespace()),
                                 VoiceActivityDetector=Mock(side_effect=RuntimeError("bad ONNX")))
        with patch("modules.vad.PROJECT_DIR", project), patch.dict(sys.modules, {"sherpa_onnx": sherpa}):
            self.assertFalse(self.get_json("/api/state")["vad_model_ready"])
            model.touch()
            self.assertTrue(self.get_json("/api/state")["vad_model_ready"])
            with self.assertLogs("modules.vad", level="WARNING"):
                self.assertIsNone(self.controller.speech_detector._silero())
            self.assertFalse(self.get_json("/api/state")["vad_model_ready"])
        sherpa.VoiceActivityDetector.assert_called_once()

    def test_cleared_mic_stats_are_sent_to_the_ui_as_null(self):
        response = self.stream()
        self.controller.publish("mic_stats", {"max_run_windows": 3, "max_run_ms": 60})
        self.assertEqual(self.next_event(response, "mic_stats")["data"]["max_run_ms"], 60)
        self.controller.publish("mic_stats", None)
        self.assertIsNone(self.next_event(response, "mic_stats")["data"])
        self.assertIsNone(self.get_json("/api/state")["mic_stats"])

    def test_config_persists_settings_and_never_exposes_key(self):
        key = "AIza-fake-value-1234"
        model = self.home / "model"
        model.mkdir()
        (model / "model.int8.onnx").touch()
        (model / "tokens.txt").touch()
        updated = self.post("/api/config", {"gemini_api_key": key, "pdf_path": str(self.home / "slides.pdf"),
                                            "alsa_device": "hw:USB,1", "timer_led_pin": 22,
                                            "model_dir": str(model), "stt_threads": 3})
        self.assertEqual(updated["api_key_masked"], "AIza••••1234")
        self.controller.publish("warning", {"message": f"test · {key}"})
        state = self.get_json("/api/state")
        self.assertTrue(state["api_key_configured"])
        self.assertTrue(state["stt_model_ready"])
        self.assertNotIn(key, json.dumps(state))
        self.assertNotIn(key, config.settings_path().read_text(encoding="utf-8"))
        saved = config.load_settings()
        self.assertEqual(saved, self.controller.settings)
        self.assertEqual(saved.model_dir, model)
        self.assertEqual(self.controller.recognizer.threads, 3)
        self.assertEqual(config.gemini_key_path().read_text(encoding="utf-8").strip(), key)
        self.post("/api/config", {"clear_api_key": True})
        self.assertFalse(config.gemini_key_path().exists())
        cleared = self.get_json("/api/state")
        self.assertFalse(cleared["api_key_configured"])
        self.assertNotIn(key, json.dumps(cleared))

    def test_text_then_manual_tool(self):
        self.engine.decide.return_value = DecisionResult(11, "set_start_timer", 120)
        outcome = self.post("/api/command/text", {"text": "2분 타이머 맞추고 시작해"})
        self.assertEqual(outcome["details"]["timer"]["state"], "RUNNING")
        self.engine.decide.assert_called_once()
        pause = self.post("/api/tool/run", {"tool_name": "pause_timer"})
        self.assertEqual(pause["details"]["timer"]["state"], "PAUSED")
        self.assertEqual(self.get_json("/api/state")["last_tool"]["tool_id"], 13)
        self.post("/api/command/text", {"text": " "}, expected=400)
        self.post("/api/tool/run", {"tool_name": "missing"}, expected=400)

    def test_sse_push_works_and_shuts_down_with_open_clients(self):
        response = self.stream()
        other = self.stream()
        self.controller.publish("stt", {"text": "다음 장", "latency_ms": 20})
        self.assertEqual(self.next_event(response, "stt")["data"]["text"], "다음 장")
        self.assertEqual(self.next_event(other, "stt")["data"]["latency_ms"], 20)
        self.server.shutdown()
        self.assertEqual(response.read(), b"")
        self.assertEqual(other.read(), b"")

    def test_sse_keeps_idle_connection_alive(self):
        with patch("server.KEEPALIVE_SECONDS", .01):
            response = self.stream()
            for _ in range(18):
                if response.readline() == b": keepalive\n":
                    break
            else:
                self.fail("keepalive frame not received")

    def test_timer_events_continue_with_remote_stopped(self):
        response = self.stream()
        self.post("/api/tool/run", {"tool_name": "set_start_timer", "value": 1})
        finished = self.next_event(response, "timer_event", lambda data: data["event"] == "FINISHED")
        self.assertEqual(finished["data"]["timer"]["remaining_seconds"], 0)
        self.assertFalse(self.get_json("/api/state")["running"])

    def test_calibration_tracks_progress_and_excludes_remote_start(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def calibrate(device, progress, cancel):
            progress("지금 한 문장을 말해 주세요.")
            release.wait(timeout=2)
            return mic_calibrate.CalibrationResult(True, "보정 완료", 1.5, -6.1, 9664, True, .0012)

        with patch("server.mic_calibrate.run_calibration", side_effect=calibrate):
            response = self.stream()
            self.post("/api/calibrate/start", {}, expected=202)
            progress = self.next_event(response, "calibration", lambda data: "message" in data)
            self.assertIn("한 문장", progress["data"]["message"])
            self.post("/api/calibrate/start", {}, expected=409)
            self.post("/api/remote/start", {}, expected=409)
            release.set()
            completed = self.next_event(response, "calibration", lambda data: data["status"] == "success")
        self.assertEqual(completed["data"]["result"]["energy_threshold"], 9664)
        self.assertTrue(completed["data"]["result"]["threshold_applied"])
        measured = self.get_json("/api/state")["calibration"]
        self.assertEqual(measured["result"]["peak_dbfs"], -6.1)
        self.assertEqual(len(measured["logs"]), 1)
        self.assertEqual(self.controller.speech_detector.noise_rms, .0012)
        self.post("/api/config", {"alsa_device": "hw:Other,0"})
        self.assertIsNone(self.controller.speech_detector.noise_rms)

    def test_remote_lifecycle_checks_and_safe_led_fallback(self):
        edges = Queue()
        edges.close = Mock()
        with patch("pipeline.gpio.ButtonEvents", return_value=edges):
            self.assertTrue(self.post("/api/remote/start", {})["running"])
            self.post("/api/calibrate/start", {}, expected=409)
            self.post("/api/config", {"stt_threads": 3}, expected=409)
            body = self.post("/api/hardware/led-test", {"pin": 23}, expected=409)
            self.assertEqual(body["message"], "리모컨 중지 후 LED 점검을 실행하세요.")
            self.assertFalse(self.post("/api/remote/stop", {})["running"])
        edges.close.assert_called_once()
        self.post("/api/hardware/led-test", {"pin": 17}, expected=400)
        with patch("server.gpio.GpioOutput", side_effect=OSError), patch("server.gpio.output_available", return_value=False):
            self.post("/api/hardware/led-test", {"pin": 23}, expected=422)
        with patch("server.gpio.GpioOutput") as output, patch.object(self.server.stopping, "wait") as sleep:
            self.assertTrue(self.post("/api/hardware/led-test", {"pin": 18})["ok"])
            sleep.assert_called_once_with(2)
            self.assertEqual(output.return_value.write.call_args_list, [call(True), call(False)])
            output.return_value.close.assert_called_once()

    def test_driver_check_reports_mic_stream_stats_in_response_and_state(self):
        with patch("pipeline.AlsaStreamMeter", return_value=Mock(available=True)), \
                patch("pipeline.gpio.output_available", return_value=False):
            status = {"available": True, "gpio_output": False, "mic_stream_stats": True}
            self.assertEqual(self.post("/api/drivers/check", {}), {"ok": True, **status})
            self.assertEqual(self.get_json("/api/state")["driver_status"], status)

    def test_remote_start_reports_missing_or_busy_button_without_starting_workers(self):
        for error, code in ((OSError("버튼 장치 없음"), 422), (OSError(EBUSY, "핀 점유 중"), 409)):
            with self.subTest(code=code), patch("pipeline.gpio.ButtonEvents", side_effect=error):
                body = self.post("/api/remote/start", {}, expected=code)
                self.assertIn("GPIO17", body["message"])
                self.assertIn(str(error), body["message"])
                self.assertFalse(self.get_json("/api/state")["running"])
                self.assertEqual(self.controller._threads, [])

    def test_remote_start_waits_for_led_test_to_release_pin(self):
        lit, release, start_requested, buttons_opened = (threading.Event() for _ in range(4))
        order = []
        edges = Queue()
        edges.close = Mock()
        led = Mock()
        led.close.side_effect = lambda: order.append("led closed")

        def wait_for_led(_seconds):
            lit.set()
            return release.wait(2)

        def open_buttons(*_args):
            order.append("buttons opened")
            buttons_opened.set()
            return edges

        remote_start = self.server.remote_start

        def start(values):
            start_requested.set()
            return remote_start(values)

        with patch("server.gpio.GpioOutput", side_effect=lambda pin: led if pin == 23 else Mock()), \
                patch("pipeline.gpio.ButtonEvents", side_effect=open_buttons), \
                patch.object(self.server.stopping, "wait", side_effect=wait_for_led), \
                patch.object(self.server, "remote_start", side_effect=start), ThreadPoolExecutor() as pool:
            pulse = pool.submit(self.post, "/api/hardware/led-test", {"pin": 23})
            try:
                self.assertTrue(lit.wait(1))
                remote = pool.submit(self.post, "/api/remote/start", {})
                self.assertTrue(start_requested.wait(1))
                self.assertFalse(buttons_opened.wait(.1))
            finally:
                release.set()
            self.assertTrue(pulse.result(timeout=2)["ok"])
            self.assertTrue(remote.result(timeout=2)["running"])
            self.post("/api/remote/stop", {})
        self.assertEqual(order, ["led closed", "buttons opened"])

    def test_pdf_open_uses_saved_file_and_focus_endpoint(self):
        pdf = self.home / "slides.pdf"
        pdf.touch()
        self.post("/api/config", {"pdf_path": str(pdf)})
        with patch.object(self.controller.presentation, "launch_or_attach", return_value=True) as open_pdf, \
                patch.object(self.controller.presentation, "focus_window", return_value=True) as focus:
            self.assertTrue(self.post("/api/pdf/open", {})["ok"])
            self.assertTrue(self.post("/api/pdf/focus", {})["ok"])
            open_pdf.assert_called_once_with(pdf)
            focus.assert_called_once()

    def test_serves_real_build_spa_and_rejects_private_paths(self):
        index = (UI_DIST / "index.html").read_bytes()
        status, mime, body = self.exchange("/")
        self.assertEqual((status, body), (200, index))
        self.assertIn("text/html", mime)
        self.assertEqual(self.exchange("/slides")[2], index)
        assets = [asset for asset in (UI_DIST / "assets").iterdir() if asset.suffix == ".js"]
        self.assertTrue(assets)
        self.assertEqual(self.exchange(f"/assets/{assets[0].name}")[2], assets[0].read_bytes())
        self.assertEqual(self.exchange("/assets/missing.js")[0], 404)
        self.assertEqual(self.exchange("/%2e%2e/package.json")[0], 404)
        self.assertEqual(self.exchange("/api/missing")[0], 404)

    def test_rejects_cross_site_post(self):
        status, _, _ = self.exchange("/api/config", {"pdf_path": "example.pdf"},
                                     headers={"Origin": "https://example.test"})
        self.assertEqual(status, 403)
        self.assertIsNone(self.controller.settings.pdf_path)
