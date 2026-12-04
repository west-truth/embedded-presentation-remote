"""버튼과 음성을 받아 발표 도구를 실행하고 UI에 이벤트를 전달한다."""
from collections import deque
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import asdict, dataclass
import http.client
import logging
import math
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

from decision import GeminiDecisionEngine
from modules import audio, gpio
from modules.alsa_meter import AlsaStreamMeter, MicStreamStats
from modules.config import DEFAULT_ALSA_DEVICE, Settings, load_gemini_key, redact_key
from modules.gesture import GestureReader
from modules.keyboard import VirtualKeyboard
from modules.presentation import Presentation
from modules.timer_core import PresentationTimer, TimerLedController
from modules.vad import SpeechDetector
from tools import ToolContext, ToolOutcome, ToolRegistry, ToolRequest
from tools.slide_search import FlashSlideSelector

LOG = logging.getLogger(__name__)
BUTTON_TOOLS = {"NEXT": "next_slide", "PREVIOUS": "previous_slide"}
STALE_MESSAGE = "명령 처리 생략 · 판단 중 발표 페이지가 바뀌었습니다."
COMMAND_ERRORS = (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException)
# AC 활성 창이 없는 입력은 S16 풀스케일의 1% 미만(약 -40 dBFS)에서 생략한다.
KERNEL_SILENCE_MAX_PEAK = 327


def check_drivers(alsa_device=DEFAULT_ALSA_DEVICE, *, meter=None):
    try:
        meter = AlsaStreamMeter(alsa_device) if meter is None else meter
        stream = meter.available
    except ValueError:
        stream = False
    gpio_output = gpio.output_available()
    return {"available": gpio_output or stream, "gpio_output": gpio_output,
            "mic_stream_stats": stream}


@dataclass(frozen=True)
class VoiceJob:
    path: Path
    nav_seq: int
    presentation_state: dict
    timer_revision: int
    released_at: float | None
    stats: MicStreamStats | None = None
    single_capture: bool = False


class ButtonUnavailable(OSError):
    def __init__(self, pin, error):
        super().__init__(f"GPIO{pin} 버튼을 열 수 없습니다. {error}")
        self.errno = error.errno


class VoiceCommandController:
    def __init__(self, settings=None, *, registry=None, decision_engine=None,
                 presentation=None, keyboard=None, timer=None, recognizer=None, slide_selector=None):
        self.settings = settings if settings is not None else Settings()
        self.registry = registry if registry is not None else ToolRegistry()
        self.presentation = presentation if presentation is not None else Presentation()
        self.keyboard = keyboard if keyboard is not None else VirtualKeyboard()
        self.timer = timer if timer is not None else PresentationTimer()
        self.recognizer = recognizer if recognizer is not None else audio.SpeechRecognizer(
            self.settings.model_dir, self.settings.stt_threads
        )
        self.speech_detector = SpeechDetector()
        self.decision = decision_engine if decision_engine is not None else GeminiDecisionEngine(self.registry)
        self.slide_selector = slide_selector if slide_selector is not None else FlashSlideSelector()

        self.keyboard_lock = threading.RLock()
        self.nav_seq = 0
        self._lifecycle_lock = threading.Lock()
        self._stop_event = None
        self._threads = []
        self._directory = None

        self._state_lock = threading.Lock()
        self._callbacks = []
        self._logs = deque(maxlen=50)
        self._state = {"last_input": None, "last_stt": None, "last_decision": None, "last_tool": None,
                       "timer_led": None,
                       "mic_stats": None, "driver_status": {
                           "available": False, "gpio_output": False, "mic_stream_stats": False
                       }}

    @property
    def running(self):
        stop_event = self._stop_event
        return stop_event is not None and not stop_event.is_set()

    def subscribe(self, callback):
        """이벤트마다 콜백을 호출한다. UI 콜백은 큐에 넣은 뒤 바로 반환한다."""
        with self._state_lock:
            self._callbacks.append(callback)

        def unsubscribe():
            with self._state_lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)
        return unsubscribe

    def publish(self, event_type, data):
        if event_type in ("input", "stt", "decision", "tool", "warning"):
            try:
                data = redact_key(data, load_gemini_key())
            except (OSError, UnicodeError):
                pass
        event = {"type": event_type, "timestamp": time.time(), "data": deepcopy(data)}
        state_key = {"input": "last_input", "stt": "last_stt", "decision": "last_decision",
                     "tool": "last_tool", "mic_stats": "mic_stats", "drivers": "driver_status"}
        with self._state_lock:
            if event_type in state_key:
                self._state[state_key[event_type]] = event["data"]
            if event_type != "timer":
                self._logs.append(event)
            callbacks = self._callbacks.copy()
        for callback in callbacks:
            try:
                callback(deepcopy(event))
            except Exception:
                LOG.exception("이벤트 구독 콜백 오류")

    def snapshot(self):
        with self._state_lock:
            state = deepcopy(self._state)
            state["recent_logs"] = deepcopy(list(self._logs))
        return {**state, **self.presentation.snapshot(), "running": self.running,
                "timer": self.timer.snapshot()}

    def check_drivers(self):
        status = check_drivers(self.settings.alsa_device)
        self.publish("drivers", status)
        return status

    def configure(self, settings):
        if (settings.model_dir, settings.stt_threads) != (self.settings.model_dir, self.settings.stt_threads):
            self.recognizer = audio.SpeechRecognizer(settings.model_dir, settings.stt_threads)
        if settings.alsa_device != self.settings.alsa_device:
            self.speech_detector.noise_rms = None
        self.settings = settings

    def open_pdf(self, path):
        with self.keyboard_lock:
            if not self.presentation.launch_or_attach(path):
                return False
            self.nav_seq += 1  # 열린 자료를 교체할 때 대기 중인 페이지 명령을 취소한다.
            return True

    def focus_pdf(self):
        with self.keyboard_lock:
            return self.presentation.focus_window()

    def start(self):
        with self._lifecycle_lock, ExitStack() as startup:
            if self.running:
                return False
            pin = self.settings.button_pin
            try:
                edges = gpio.ButtonEvents(pin, self.settings.gpio_chip)
            except OSError as error:
                raise ButtonUnavailable(pin, error) from error
            startup.callback(edges.close)

            warnings = []
            if self.settings.pdf_path and (
                    not self.presentation.window or self.presentation.visible_page(require_focus=False) is None):
                if not self.open_pdf(self.settings.pdf_path):
                    warnings.append("MuPDF 발표 창을 확보하지 못했습니다.")
            if self.presentation.window:
                try:
                    with self.keyboard_lock:
                        self.keyboard.open()
                    startup.callback(self.keyboard.close)
                except OSError as error:
                    warnings.append(str(error))
            try:
                meter = AlsaStreamMeter(self.settings.alsa_device)
            except ValueError as error:
                meter = None
                warnings.append(f"ALSA 장치 설정 오류 · {error}")
            status = check_drivers(self.settings.alsa_device, meter=meter)
            stop_event, jobs = threading.Event(), Queue(maxsize=2)
            directory = TemporaryDirectory(prefix="voice-command-")
            startup.callback(directory.cleanup)
            self._directory, self._stop_event = directory, stop_event
            self._threads = [
                threading.Thread(name="voice-worker", target=self.voice_worker, args=(jobs, stop_event)),
                threading.Thread(name="timer-poll", target=self._poll_timer, args=(stop_event,)),
                threading.Thread(name="buttons", target=self._buttons,
                                 args=(edges, jobs, stop_event, Path(directory.name), meter)),
            ]
            try:
                for thread in self._threads:
                    thread.start()
            except RuntimeError:
                stop_event.set()
                for thread in self._threads:
                    if thread.ident is not None:
                        thread.join()
                self._threads.clear()
                self._directory = self._stop_event = None
                raise
            startup.pop_all()  # 버튼 스레드와 stop()이 자원 정리를 맡는다.
        self.publish("drivers", status)
        for message in warnings:
            self.publish("warning", {"message": message})
        self.publish("running", {"running": True})
        return True

    def stop(self):
        if threading.current_thread() in self._threads:
            raise RuntimeError("stop()은 컨트롤러 작업 스레드 밖에서 호출하세요.")
        with self._lifecycle_lock:
            if not self.running:
                with self.keyboard_lock:
                    self.keyboard.close()
                return False
            with self.keyboard_lock:
                self._stop_event.set()
            for thread in self._threads:
                thread.join()
            self._threads.clear()
            try:
                with self.keyboard_lock:
                    self.keyboard.close()
            finally:
                self._directory.cleanup()
                self._directory = None
                self._stop_event = None
        self.publish("running", {"running": False})
        return True

    def run_text_command(self, text):
        stop_event = self._stop_event
        nav_seq, state, revision = self._command_state()
        self.publish("input", {"source": "text", "text": text})
        return self._decide_and_run(text, state, nav_seq, revision, stop_event, "text")

    def run_manual_tool(self, tool_name, value=None):
        return self._run_direct_tool(tool_name, value, "manual")

    def handle_button(self, action):
        return self._run_direct_tool(BUTTON_TOOLS[action], None, "button")

    def _command_state(self):
        with self.keyboard_lock:
            return self.nav_seq, self.presentation.snapshot(), self.timer.snapshot()["revision"]

    def _presentation_changed(self, state, nav_seq):
        if nav_seq != self.nav_seq:
            return True
        current = self.presentation.snapshot()
        return any(current[key] != state[key] for key in ("window_id", "pdf", "current_page"))

    def _run_direct_tool(self, name, value, source):
        stop_event = self._stop_event
        spec = self.registry.get(name)
        text = value if spec and spec.kind == "system2" and isinstance(value, str) else ""
        request_value = None if text else value
        self.publish("input", {"source": source, "tool_name": name, "value": value})
        # 버튼과 수동 코드 도구는 최신 페이지를 읽고 바로 실행한다.
        if spec and spec.kind == "system2":
            nav_seq, state, _ = self._command_state()
            outcome = self._execute(name, request_value, text, state, nav_seq, None, stop_event)
        else:
            with self.keyboard_lock:
                nav_seq, state, _ = self._command_state()
                outcome = self._execute(name, request_value, text, state, nav_seq, None, stop_event)
        return self._report_tool(name, source, outcome)

    def _decide_and_run(self, text, state, nav_seq, revision, stop_event, source, released_at=None):
        if stop_event is not None and stop_event.is_set():
            return ToolOutcome(False, "작업이 종료되었습니다.")
        try:
            result = self.decision.decide(text, state)
        except COMMAND_ERRORS as error:
            outcome = ToolOutcome(False, str(error))
            self.publish("decision", {"source": source, "error": str(error)})
            return self._report_tool("none", source, outcome, released_at)

        self.publish("decision", {"source": source, **asdict(result)})
        if result.tool_name == "none":
            outcome = ToolOutcome(False, result.message)
        else:
            outcome = self._execute(result.tool_name, result.param_value, text, state, nav_seq,
                                    revision, stop_event)
        return self._report_tool(result.tool_name, source, outcome, released_at)

    def _execute(self, name, value, text, state, nav_seq, revision, stop_event):
        page = state["current_page"]
        request = ToolRequest(name, value, text, page, state["page_count"], revision)

        def check_active():
            if stop_event is not None and stop_event.is_set():
                raise ValueError("작업이 종료되었습니다.")

        def send_keys(command, changes_page):
            # System 2가 모델을 호출하는 동안에는 잠금을 잡지 않는다.
            with self.keyboard_lock:
                check_active()
                if self._presentation_changed(state, nav_seq):
                    raise ValueError(STALE_MESSAGE)
                self.keyboard.open()
                focused_page = self.presentation.visible_page()
                if focused_page is None:
                    raise ValueError("MuPDF 창에 키보드 포커스를 줄 수 없습니다.")
                if focused_page != page:
                    raise ValueError(STALE_MESSAGE)
                if not self.keyboard.send_command(command):
                    raise OSError("키보드 입력에 실패했습니다.")
                if changes_page:
                    self.nav_seq += 1
                    self.presentation.wait_for_page_update(page, command)

        context = ToolContext(self.presentation, self.timer, send_keys, self.slide_selector.choose_slide)
        spec = self.registry.get(name)
        try:
            with self.keyboard_lock:
                check_active()
                if spec and spec.needs_pdf and nav_seq != self.nav_seq:
                    raise ValueError(STALE_MESSAGE)
                if spec is None or spec.kind == "code":
                    return self.registry.execute(context, request)
            return self.registry.execute(context, request)
        except COMMAND_ERRORS as error:
            return ToolOutcome(False, str(error))

    def _report_tool(self, name, source, outcome, released_at=None):
        spec = self.registry.get(name)
        data = {"source": source, "tool_name": name, "tool_id": spec.id if spec else 0, **asdict(outcome)}
        if released_at is not None:
            data["after_release_ms"] = round((time.monotonic() - released_at) * 1000)
        self.publish("tool", data)
        return outcome

    def _poll_timer(self, stop_event):
        pin = self.settings.timer_led_pin
        if pin in (self.settings.button_pin, self.settings.recording_led_pin):
            pin = 0
        led = TimerLedController(pin)
        previous = None
        try:
            while not stop_event.is_set():
                with self.timer.lock:
                    now = self.timer.clock()
                    state = self.timer.snapshot(now)
                    led.sync(state, now)
                    events = self.timer.poll_events(now)
                status = led.read_status()
                mode = status.mode_name if status else None
                current = (state, mode)
                if current != previous:
                    led_state = asdict(status) if status else None
                    with self._state_lock:
                        self._state["timer_led"] = led_state
                    self.publish("timer", {**state, "led": led_state})
                    previous = current
                for event in events:
                    self.publish("timer_event", {"event": event, "timer": state})
                stop_event.wait(.05)
        finally:
            led.close()
            with self._state_lock:
                self._state["timer_led"] = None

    def _buttons(self, edges, jobs, stop_event, directory, meter):
        led = None
        try:
            previous = meter.read_stats() if meter else None
            last_capture_seq = previous.capture_seq if previous is not None else None
            pin = self.settings.recording_led_pin
            if pin > 0 and pin != self.settings.button_pin:
                try:
                    led = gpio.GpioOutput(pin)
                except OSError as error:
                    self.publish("warning", {"message": str(error)})
            reader = GestureReader(edges)
            number = 0
            while not stop_event.is_set():
                action = reader.next_action(stop_event)
                if stop_event.is_set():
                    break
                if action in BUTTON_TOOLS:
                    self.handle_button(action)
                elif action == "PTT_START":
                    number += 1
                    path = directory / f"utterance-{number}.pcm"
                    last_capture_seq = self._queue_recording(
                        path, reader, led, meter, jobs, stop_event, last_capture_seq,
                    )
        except OSError as error:
            self.publish("warning", {"message": str(error)})
        finally:
            edges.close()
            if led is not None:
                led.close()

    def _queue_recording(self, path, reader, led, meter, jobs, stop_event, last_capture_seq):
        nav_seq, state, revision = self._command_state()
        self.publish("input", {"source": "voice", "status": "recording"})
        queued = False
        wait_for_release = False
        try:
            recorded, released_at, stats = self._record(path, reader, led, meter, stop_event, last_capture_seq)
            single_capture = False
            if stats is not None:
                # XRUN 복구로 START가 반복되면 통계는 마지막 캡처 구간만 포함한다.
                single_capture = last_capture_seq is not None and stats.capture_seq == last_capture_seq + 1
                # Discarded recordings can still advance the driver sequence.
                last_capture_seq = stats.capture_seq
            if recorded:
                wait_for_release = released_at is None
                jobs.put_nowait(VoiceJob(path, nav_seq, state, revision, released_at, stats,
                                         single_capture=single_capture))
                queued = True
        except Full:
            self.publish("warning", {"message": "처리 대기 중인 음성 명령이 많습니다."})
        except COMMAND_ERRORS as error:
            self.publish("warning", {"message": f"녹음 오류 · {error}"})
        finally:
            if not queued:
                path.unlink(missing_ok=True)
                self.publish("input", {"source": "voice", "status": "discarded"})
            if wait_for_release:
                reader.wait_release(stop_event)
        return last_capture_seq

    def _record(self, path, reader, led, meter, stop_event, last_capture_seq):
        try:
            process = audio.start_recording(path, self.settings.alsa_device)
        except OSError:
            reader.wait_release(stop_event)
            raise
        started = time.monotonic()
        ready, released_at = False, None
        try:
            while process.poll() is None and not stop_event.is_set():
                if reader.check_released(.01):
                    released_at = time.monotonic()
                    break
                elapsed = time.monotonic() - started
                if not ready and path.exists() and path.stat().st_size:
                    ready = True
                    self._recording_light(led, True)
                if (not ready and elapsed >= .6) or elapsed >= audio.MAX_RECORDING_SECONDS:
                    break
        finally:
            self._recording_light(led, False)
            tail = 0
            if released_at is not None and not stop_event.is_set():
                remaining = audio.MAX_RECORDING_SECONDS - (time.monotonic() - started)
                tail = min(audio.RECORDING_TAIL_SECONDS, max(0, remaining))
            status = audio.stop_recording(process, tail)

        if stop_event.is_set():
            return False, released_at, None
        stats = meter.read_stats() if meter else None
        if stats is not None and stats.capture_seq == last_capture_seq:
            stats = None
        ready = path.exists() and path.stat().st_size > 0
        if status or not ready:
            self.publish("warning", {"message": f"녹음 오류 {status}" if status else "마이크 입력 없음"})
            if released_at is None:
                reader.wait_release(stop_event)
            return False, released_at, stats
        return True, released_at, stats

    def _recording_light(self, led, active):
        if led is not None:
            try:
                led.write(active)
            except OSError as error:
                LOG.warning("녹음 LED 오류 · %s", error)

    def voice_worker(self, jobs, stop_event):
        while not stop_event.is_set():
            try:
                job = jobs.get(timeout=.1)
            except Empty:
                continue
            try:
                if not stop_event.is_set():
                    self._process_voice(job, stop_event)
            except (ImportError, RuntimeError, OSError, ValueError) as error:
                self.publish("warning", {"message": f"음성 처리 오류 · {error}"})
            finally:
                job.path.unlink(missing_ok=True)

    def _voice_stale_message(self, job):
        with self.keyboard_lock:
            if self._presentation_changed(job.presentation_state, job.nav_seq):
                return STALE_MESSAGE
            if self.timer.snapshot()["revision"] != job.timer_revision:
                return "명령 처리 생략 · 녹음 이후 타이머 상태가 바뀌었습니다."
        return None

    def _process_voice(self, job, stop_event):
        self.publish("input", {"source": "voice", "status": "recorded"})
        stats = job.stats
        if stats is None:
            self.publish("mic_stats", None)
        else:
            self.publish("mic_stats", {**asdict(stats), "max_run_ms": stats.max_run_ms,
                                       "peak_percent": round(stats.peak_percent, 1)})
            if stats.clip_windows >= 3:
                self.publish("warning", {"message": f"마이크 입력 포화 · {stats.clip_windows}/{stats.total_windows}창"})
            if job.single_capture and stats.supported and stats.pcm_frames == 0:
                self.publish("stt", {"text": "", "skipped": "커널에서 PCM 프레임을 받지 못했습니다."})
                return

        message = self._voice_stale_message(job)
        if message is not None:
            return self._report_tool("none", "voice", ToolOutcome(False, message), job.released_at)

        if (job.single_capture and stats is not None and stats.supported
                and stats.pcm_frames >= math.ceil(stats.stream_rate * audio.MIN_RECORDING_SECONDS)
                and stats.total_windows > 0 and stats.active_windows == 0
                and stats.stream_peak <= KERNEL_SILENCE_MAX_PEAK):
            try:
                pcm_size = job.path.stat().st_size
            except OSError:
                pcm_size = 0
            if pcm_size >= math.ceil(audio.SAMPLE_RATE * audio.MIN_RECORDING_SECONDS) * 2:
                self.publish("stt", {
                    "text": "",
                    "skipped": "입력이 너무 작아 음성 인식을 생략했습니다 (커널 AC 활성 0창) · "
                               "마이크에 가까이 대고 다시 말해 주세요.",
                })
                return

        samples = audio.read_samples(job.path)
        message = self._voice_stale_message(job)
        if message is not None:
            return self._report_tool("none", "voice", ToolOutcome(False, message), job.released_at)
        if samples is None:
            self.publish("stt", {"text": "", "skipped": "녹음이 너무 짧거나 전체가 포화되었습니다."})
            return

        detection = self.speech_detector.detect(samples)
        vad_summary = {"vad_method": detection.method, "speech_ms": detection.speech_ms,
                       "total_ms": detection.total_ms}
        if detection.samples is None:
            self.publish("stt", {"text": "", "skipped": detection.skip_reason, **vad_summary})
            return

        started = time.monotonic()
        text = self.recognizer.recognize(detection.samples).strip()
        self.publish("stt", {"text": text, "latency_ms": round((time.monotonic() - started) * 1000),
                             "cropped_ms": detection.cropped_ms, **vad_summary})
        if any(ch.isalnum() for ch in text):
            self._decide_and_run(text, job.presentation_state, job.nav_seq, job.timer_revision,
                                 stop_event, "voice", job.released_at)
