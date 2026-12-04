"""정적 대시보드, JSON 제어 API, 컨트롤러 이벤트를 제공한다."""
from collections import deque
from copy import deepcopy
from dataclasses import asdict
from errno import EBUSY
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
from pathlib import Path
import platform
from queue import Empty, Full, Queue
import threading
import time
from urllib.parse import unquote, urlsplit

from modules import audio, config, gpio, mic_calibrate
from pipeline import ButtonUnavailable

LOG = logging.getLogger(__name__)
UI_DIST = config.PROJECT_DIR / "ui" / "dist"
MAX_JSON_SIZE = 64 * 1024
KEEPALIVE_SECONDS = 10


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class VoiceCommandServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, controller, host, port, *, dist_dir=UI_DIST, settings_file=None):
        self.controller = controller
        self.dist_dir = Path(dist_dir).resolve()
        self.settings_file = settings_file
        self.stopping = threading.Event()
        self.control_lock = threading.Lock()
        self.calibration_lock = threading.Lock()
        self.calibration_thread = None
        self.calibration_status = "idle"
        self.calibration_log = deque(maxlen=30)
        self.calibration_result = None
        self.last_timer_state = None
        super().__init__((host, port), RequestHandler)

    def active_key(self):
        try:
            return config.load_gemini_key()
        except (OSError, UnicodeError):
            return ""

    def public_config(self, key=None):
        settings = self.controller.settings
        key = self.active_key() if key is None else key
        return {**config.settings_values(settings), "api_key_configured": bool(key),
                "api_key_masked": config.masked_key(key)}

    def state(self):
        settings = self.controller.settings
        try:
            audio.find_model_dir(settings.model_dir)
            model_ready = True
        except OSError:
            model_ready = False
        with self.calibration_lock:
            calibration = {"status": self.calibration_status, "logs": list(self.calibration_log),
                           "result": deepcopy(self.calibration_result)}
        return {**self.controller.snapshot(), **self.public_config(), "stt_model_ready": model_ready,
                "vad_model_ready": self.controller.speech_detector.silero_ready(),
                "calibration": calibration, "platform": platform.system()}

    def ensure_accepting(self):
        if self.stopping.is_set():
            raise APIError(503, "서버를 종료하는 중입니다.")

    def save_config(self, values):
        clear = values.get("clear_api_key", False)
        key = values.get("gemini_api_key", "")
        if type(clear) is not bool or not isinstance(key, str) or len(key) > 512:
            raise ValueError("Gemini API 키 설정값을 확인하세요.")
        key = key.strip()
        if key and (not key.isascii() or any(char.isspace() or not char.isprintable() for char in key)):
            raise ValueError("Gemini API 키에는 공백이나 제어 문자를 넣을 수 없습니다.")
        with self.control_lock:
            self.ensure_accepting()
            current = self.controller.settings
            updated = config.update_settings(current, values)
            changed = any(getattr(updated, field) != getattr(current, field)
                          for field in ("alsa_device", "timer_led_pin", "stt_threads", "model_dir"))
            if changed and (self.controller.running or self.calibration_running()):
                raise APIError(409, "리모컨과 마이크 보정을 종료한 뒤 장치 설정을 변경하세요.")
            if updated != current:
                config.save_settings(updated, self.settings_file)
                self.controller.configure(updated)
            if clear or key:
                config.save_gemini_key("" if clear else key)
            state = self.public_config()
            self.controller.publish("config", state)
        return {"ok": True, **state}

    def open_pdf(self, values):
        with self.control_lock:
            self.ensure_accepting()
            settings = config.update_settings(self.controller.settings, values)
            path = settings.pdf_path
            if not path or path.suffix.lower() != ".pdf" or not path.is_file():
                raise APIError(422, "열 수 있는 PDF 파일 경로를 입력하세요.")
            if not self.controller.open_pdf(path):
                raise APIError(422, "PDF 페이지나 MuPDF 창을 확보하지 못했습니다. pdftotext, X11 세션과 xdotool을 확인하세요.")
            state = self.controller.presentation.snapshot()
            self.controller.publish("config", {"presentation": state})
            return {"ok": True, **state}

    def focus_pdf(self, _values):
        with self.control_lock:
            self.ensure_accepting()
            if not self.controller.focus_pdf():
                raise APIError(422, "포커스를 줄 MuPDF 창이 없습니다.")
        return {"ok": True}

    def remote_start(self, _values):
        with self.control_lock:
            self.ensure_accepting()
            if self.calibration_running():
                raise APIError(409, "마이크 보정이 끝난 뒤 리모컨을 시작하세요.")
            try:
                self.controller.start()
            except ButtonUnavailable as error:
                raise APIError(409 if error.errno == EBUSY else 422, str(error)) from error
        return {"ok": True, "running": self.controller.running}

    def remote_stop(self, _values):
        with self.control_lock:
            self.ensure_accepting()
            self.controller.stop()
        return {"ok": True, "running": False}

    def calibration_running(self):
        with self.calibration_lock:
            return self.calibration_status == "running"

    def start_calibration(self, _values):
        with self.control_lock:
            self.ensure_accepting()
            if self.controller.running or self.calibration_running():
                raise APIError(409, "리모컨을 중지하고 진행 중인 마이크 보정이 끝난 뒤 시작하세요.")
            with self.calibration_lock:
                self.calibration_status = "running"
                self.calibration_log.clear()
                self.calibration_result = None
            self.controller.publish("calibration", {"status": "running", "started": True})
            self.calibration_thread = threading.Thread(
                target=self.calibrate, args=(self.controller.settings.alsa_device,), name="mic-calibration",
            )
            self.calibration_thread.start()
        return {"ok": True}

    def calibrate(self, device):
        def progress(message):
            with self.calibration_lock:
                self.calibration_log.append(message)
            self.controller.publish("calibration", {"status": "running", "message": message})

        try:
            result = mic_calibrate.run_calibration(device, progress, cancel=self.stopping)
        except Exception:
            LOG.exception("마이크 보정 작업 오류")
            result = mic_calibrate.CalibrationResult(False, "마이크 보정 중 오류가 발생했습니다.")
        status = "success" if result.ok else "error"
        data = asdict(result)
        with self.calibration_lock:
            if result.ok:
                self.controller.speech_detector.noise_rms = result.noise_rms
            self.calibration_status = status
            self.calibration_result = data
        self.controller.publish("calibration", {"status": status, "result": data})

    def test_led(self, values):
        pin = values.get("pin")
        if type(pin) is not int or pin not in (18, 23):
            raise ValueError("LED 점검 핀은 18 또는 23을 입력하세요.")
        with self.control_lock:
            self.ensure_accepting()
            if self.controller.running:
                raise APIError(409, "리모컨 중지 후 LED 점검을 실행하세요.")
            try:
                led = gpio.GpioOutput(pin)
            except OSError as error:
                if not gpio.output_available():
                    raise APIError(422, "/dev/mygpio_output 드라이버를 사용할 수 없습니다.") from error
                raise APIError(409, f"GPIO{pin}에 접근할 수 없습니다. 장치 권한을 확인하세요.") from error
            try:
                led.write(True)
                self.stopping.wait(2)
                led.write(False)
            finally:
                led.close()
        return {"ok": True, "message": f"GPIO{pin} LED 점검을 마쳤습니다."}

    def refresh_drivers(self, _values):
        return {"ok": True, **self.controller.check_drivers()}

    def text_command(self, values):
        text = values.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            raise ValueError("명령을 1~1000자로 입력하세요.")
        return asdict(self.controller.run_text_command(text.strip()))

    def run_tool(self, values):
        name = values.get("tool_name")
        if not isinstance(name, str) or not self.controller.registry.get(name):
            raise ValueError("등록된 도구 이름을 입력하세요.")
        value = values.get("value")
        if value is not None and (type(value) not in (str, int) or len(str(value)) > 1000):
            raise ValueError("도구 입력값을 확인하세요.")
        return asdict(self.controller.run_manual_tool(name, value))

    def service_actions(self):
        # 웹에서 시작한 타이머는 버튼 리모컨이 중지된 동안에도 갱신한다.
        if not self.control_lock.acquire(blocking=False):
            return
        try:
            if self.controller.running:
                self.last_timer_state = None
                return
            timer = self.controller.timer
            with timer.lock:
                now = timer.clock()
                state = timer.snapshot(now)
                events = timer.poll_events(now)
            if state != self.last_timer_state:
                self.controller.publish("timer", {**state, "led": None})
                self.last_timer_state = state
            for event in events:
                self.controller.publish("timer_event", {"event": event, "timer": state})
        finally:
            self.control_lock.release()

    def shutdown(self):
        self.stopping.set()
        super().shutdown()

    def server_close(self):
        self.stopping.set()
        super().server_close()
        with self.control_lock:
            worker = self.calibration_thread
        if worker is not None:
            worker.join()


POST_ROUTES = {
    "/api/config": "save_config",
    "/api/pdf/open": "open_pdf",
    "/api/pdf/focus": "focus_pdf",
    "/api/remote/start": "remote_start",
    "/api/remote/stop": "remote_stop",
    "/api/calibrate/start": "start_calibration",
    "/api/hardware/led-test": "test_led",
    "/api/drivers/check": "refresh_drivers",
    "/api/command/text": "text_command",
    "/api/tool/run": "run_tool",
}


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VoiceCommand"

    def log_message(self, _format, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, body, content_type, cache_control="no-store"):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json_reply(self, status, value):
        value = config.redact_key(value, self.server.active_key())
        self.reply(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def guard(self):
        host = self.headers.get("Host", "")
        if self.server.server_address[0] == "127.0.0.1" and host.split(":", 1)[0].lower() not in (
                "127.0.0.1", "localhost"):
            raise APIError(403, "허용된 로컬 서버 주소로 접속하세요.")
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in (f"http://{host.lower()}", f"https://{host.lower()}"):
            raise APIError(403, "다른 사이트에서 보낸 요청입니다.")
        self.server.ensure_accepting()

    def do_GET(self):
        try:
            self.guard()
            path = urlsplit(self.path).path
            if path == "/api/state":
                self.json_reply(200, self.server.state())
            elif path == "/api/tools":
                self.json_reply(200, self.server.controller.registry.list_specs())
            elif path == "/api/events" and self.command == "GET":
                self.stream_events()
            elif path == "/api" or path.startswith("/api/"):
                raise APIError(404, "등록된 API가 없습니다.")
            else:
                self.serve_static(path)
        except APIError as error:
            self.json_reply(error.status, {"ok": False, "message": str(error)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    do_HEAD = do_GET

    def do_POST(self):
        try:
            self.guard()
            path = urlsplit(self.path).path
            action = POST_ROUTES.get(path)
            if not action:
                raise APIError(404, "등록된 API가 없습니다.")
            values = self.read_json()
            result = getattr(self.server, action)(values)
            self.json_reply(202 if path == "/api/calibrate/start" else 200, result)
        except APIError as error:
            self.json_reply(error.status, {"ok": False, "message": str(error)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except ValueError as error:
            self.json_reply(400, {"ok": False, "message": str(error)})
        except OSError:
            LOG.exception("Voice Command API 처리 오류")
            self.json_reply(500, {"ok": False, "message": "파일 또는 장치에 접근할 수 없습니다."})

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "Content-Type은 application/json이어야 합니다.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise APIError(400, "잘못된 요청 길이입니다.") from None
        if not 0 <= size <= MAX_JSON_SIZE:
            raise APIError(413, "요청 내용이 너무 큽니다.")
        if size == 0:
            return {}
        try:
            values = json.loads(self.rfile.read(size))
        except (UnicodeError, ValueError, RecursionError):
            raise APIError(400, "요청 본문에 올바른 JSON을 보내세요.") from None
        if not isinstance(values, dict):
            raise ValueError("요청 본문에는 JSON 객체가 필요합니다.")
        return values

    def serve_static(self, path):
        relative = unquote(path).lstrip("/")
        root = self.server.dist_dir
        try:
            file = (root / relative).resolve()
        except (ValueError, OSError):
            raise APIError(404, "파일을 찾을 수 없습니다.") from None
        if not file.is_relative_to(root):
            raise APIError(404, "파일을 찾을 수 없습니다.")
        if not file.is_file():
            if relative.startswith("assets/") or Path(relative).suffix:
                raise APIError(404, "빌드 파일을 찾을 수 없습니다.")
            file = root / "index.html"
        if not file.is_file():
            raise APIError(503, "ui/dist/index.html이 없습니다. PC에서 UI를 빌드해 주세요.")
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if file.suffix in (".js", ".css", ".html"):
            mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}[file.suffix] + "; charset=utf-8"
        cache = "public, max-age=31536000, immutable" if relative.startswith("assets/") else "no-cache"
        self.reply(200, file.read_bytes(), mime, cache)

    def stream_events(self):
        inbox = Queue(maxsize=64)

        def enqueue(event):
            try:
                inbox.put_nowait(event)
            except Full:
                try:
                    inbox.get_nowait()
                    inbox.put_nowait(event)
                except (Empty, Full):
                    pass

        unsubscribe = self.server.controller.subscribe(enqueue)
        self.close_connection = True
        self.connection.settimeout(1)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            keepalive = time.monotonic() + KEEPALIVE_SECONDS
            while not self.server.stopping.is_set():
                try:
                    event = inbox.get(timeout=.2)
                except Empty:
                    if time.monotonic() >= keepalive:
                        self.wfile.write(b": keepalive\n\n")
                        keepalive = time.monotonic() + KEEPALIVE_SECONDS
                    continue
                event = config.redact_key(event, self.server.active_key())
                data = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"event: {event['type']}\ndata: {data}\n\n".encode("utf-8"))
                keepalive = time.monotonic() + KEEPALIVE_SECONDS
        except OSError:
            pass
        finally:
            unsubscribe()


def create_server(controller, host="127.0.0.1", port=8765, **options):
    return VoiceCommandServer(controller, host, port, **options)
