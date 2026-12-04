import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import audio, config, gpio, mic_calibrate
from modules.alsa_meter import AlsaStreamMeter, parse_alsa_target
from modules.candidates import extract_candidates
from modules.gesture import GestureReader
from modules.presentation import Presentation, SlideIndex
from modules.timer_core import PresentationTimer, TimerLedController


class ConfigAndAudioTests(unittest.TestCase):
    def test_key_precedence_and_atomic_storage(self):
        with TemporaryDirectory() as folder, patch("modules.config.Path.home", return_value=Path(folder)), \
                patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            old_file = Path(folder) / ".config" / "voice-remote" / "gemini.key"
            old_file.parent.mkdir(parents=True)
            old_file.write_text("old", encoding="utf-8-sig")
            self.assertEqual(config.load_gemini_key(), "old")
            config.save_gemini_key("  main-key ")
            self.assertEqual(config.load_gemini_key(), "main-key")
            with patch.dict(os.environ, {"GEMINI_API_KEY": "env-key"}):
                self.assertEqual(config.load_gemini_key(), "env-key")
            self.assertEqual(list(config.gemini_key_path().parent.iterdir()), [config.gemini_key_path()])
            config.save_gemini_key("")
            self.assertEqual(config.load_gemini_key(), "old")
            self.assertEqual(old_file.read_text(encoding="utf-8-sig"), "old")

    def test_model_search_uses_complete_local_before_sibling(self):
        with TemporaryDirectory() as folder:
            project = Path(folder) / "voice-command"
            current = project / "model" / "sensevoice-ko"
            fallback = project.parent / "voice-remote" / "model" / "sensevoice-ko"
            for target in (current, fallback):
                target.mkdir(parents=True)
                (target / "model.int8.onnx").touch()
            (fallback / "tokens.txt").touch()
            with patch("modules.audio.PROJECT_DIR", project):
                self.assertEqual(audio.find_model_dir(), fallback)
                (current / "tokens.txt").touch()
                self.assertEqual(audio.find_model_dir(), current)
                self.assertEqual(audio.find_model_dir(fallback), fallback)
                with self.assertRaises(FileNotFoundError):
                    audio.find_model_dir(project / "missing")

    def test_pcm_full_scale_is_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "clipped.pcm"
            path.write_bytes(np.full(4000, -32768, dtype="<i2").tobytes())
            with self.assertLogs("modules.audio", level="WARNING"):
                self.assertIsNone(audio.read_samples(path))


class CandidatesTests(unittest.TestCase):
    def test_pages_and_stt_spelling(self):
        for text, expected in (("열 두 쪽", [12]), ("스무세 페이 지", [23]),
                               ("제백이십삼쪽", [123]), ("13페이요", [13]),
                               ("12쪽 말고 15쪽", [12, 15]), ("이쪽으로 가줘", []),
                               ("2:30쪽", []), ("마이너스 삼 쪽", [-3])):
            with self.subTest(text=text):
                pages = extract_candidates(text)["page"]
                self.assertEqual([item["value"] for item in pages.values()], expected)

    def test_duration_corrections_compounds_and_half_units(self):
        for text, expected in (("이 분 삼십초", [150]), ("1시간2분3초", [3723]),
                               ("한 시간 반", [5400]), ("반 분", [30]),
                               ("1분 말고 1.5분", [60, 90]), ("- 2분", [-120]),
                               ("2:30초", [])):
            with self.subTest(text=text):
                duration = extract_candidates(text)["duration"]
                self.assertEqual([item["value"] for item in duration.values()], expected)


class GestureTests(unittest.TestCase):
    def test_hold_and_release(self):
        edges = Queue()
        reader = GestureReader(edges, hold_ns=1_000_000)
        edges.put(gpio.GPIOEvent(17, gpio.RISING, time.monotonic_ns() - 10_000_000, 1))
        self.assertEqual(reader.next_action(), "PTT_START")
        self.assertFalse(reader.check_released())
        edges.put(gpio.GPIOEvent(17, gpio.FALLING, time.monotonic_ns(), 2))
        self.assertTrue(reader.check_released())


class TimerTests(unittest.TestCase):
    def test_timer_monotonic_pause_resume_and_stale_revision(self):
        timer = PresentationTimer(clock=lambda: 100)
        first = timer.apply("set_start_timer", 120, now=100)
        paused = timer.apply("pause_timer", now=130)
        self.assertEqual(paused["remaining_seconds"], 90)
        self.assertEqual(timer.snapshot(now=150)["remaining_seconds"], 90)
        with self.assertRaises(ValueError):
            timer.apply("reset_timer", expected_revision=first["revision"], now=150)
        resumed = timer.apply("start_timer", now=150)
        self.assertEqual(resumed["deadline"], 240)
        self.assertEqual(timer.apply("start_timer", now=151)["revision"], resumed["revision"])
        self.assertEqual(timer.snapshot(now=190)["remaining_seconds"], 50)
        self.assertIn("MILESTONE_60", timer.poll_events(now=190))
        self.assertEqual(timer.snapshot(now=240)["state"], "FINISHED")
        self.assertEqual(timer.poll_events(now=240), ["FINISHED"])
        self.assertEqual(timer.snapshot(now=840)["state"], "IDLE")

    def test_led_defers_final_blink_to_kernel_and_cancels_on_close(self):
        with patch("modules.timer_core.GpioOutput") as output_type:
            led = TimerLedController()
        output_type.assert_called_once_with(23)
        output = output_type.return_value
        timer = PresentationTimer(clock=lambda: 0)
        led.sync(timer.apply("set_start_timer", 90, now=0), now=0)
        led.sync(timer.snapshot(now=2), now=2)
        led.sync(timer.apply("pause_timer", now=5), now=5)
        led.sync(timer.apply("start_timer", now=10), now=10)
        led.sync(timer.snapshot(now=95), now=95)
        self.assertEqual(output.set_timer_ms.call_args_list, [call(90000), call(0), call(85000)])
        led.close()
        output.set_timer_ms.assert_called_with(0)
        output.close.assert_called_once()


class DriverTests(unittest.TestCase):
    def test_gpio_output_uses_existing_ioctl_and_readback(self):
        ioctl = Mock()
        with patch.dict(sys.modules, {"fcntl": SimpleNamespace(ioctl=ioctl)}), \
                patch("modules.gpio.output_available", return_value=True), \
                patch("modules.gpio.os.open", return_value=7), \
                patch("modules.gpio.os.write") as write, \
                patch("modules.gpio.os.read", side_effect=[b"1", b"1 WARN\n"]), \
                patch("modules.gpio.os.close") as close:
            led = gpio.GpioOutput(23)
            led.set_timer_ms(60000)
            self.assertEqual(led.read(), 1)
            self.assertEqual(led.read_status().mode_name, "WARN")
            led.close()
        self.assertEqual(ioctl.call_args_list, [call(7, ord("G") << 8, 23), call(7, (ord("G") << 8) | 1, 60000)])
        write.assert_called_once_with(7, b"0")
        close.assert_called_once_with(7)

    def test_alsa_controls_accept_card_and_pcm_device(self):
        self.assertEqual(parse_alsa_target("hw:USB,2"), ("USB", 2))
        output = ": values=3,8000,25,20,2,10000,5,16000"
        with patch("modules.alsa_meter.sys.platform", "linux"), \
                patch("modules.alsa_meter.subprocess.check_output", return_value=output) as command:
            meter = AlsaStreamMeter("plughw:CARD=USB,DEV=2")
            stats = meter.read_stats()
            self.assertTrue(stats.supported)
            self.assertEqual(stats.active_windows, 20)
            self.assertTrue(meter.supports("Mic Check Stats"))
            self.assertIn("iface=PCM,name=Mic Check Stats,device=2", command.call_args.args[0])


class MicCalibrationTests(unittest.TestCase):
    def test_pcm_20ms_analysis(self):
        quiet = np.full(mic_calibrate.RATE, 16, dtype="<i2")
        speech = np.full(mic_calibrate.RATE, 16384, dtype="<i2")
        levels = mic_calibrate.analyze_pcm(quiet.tobytes() + speech.tobytes())
        self.assertAlmostEqual(levels.peak_dbfs, -6.02, places=2)
        self.assertEqual(levels.speech_seconds, 1)
        self.assertEqual(levels.clip_percent, 0)
        self.assertIsNone(mic_calibrate.analyze_pcm(quiet.tobytes() * 2).peak_dbfs)
        with self.assertRaises(ValueError):
            mic_calibrate.analyze_pcm(b"")

    def test_progress_callback_and_energy_threshold(self):
        meter = Mock(card="USB", device=0)
        meter.mixer.return_value = ": values=0"
        levels = mic_calibrate.SpeechLevels(-60, 1, -6, 0, -6)
        logs = []
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", return_value=0.0), \
                patch("modules.mic_calibrate.measure", return_value=levels):
            self.assertTrue(mic_calibrate.calibrate(progress=logs.append))
        self.assertTrue(any("보정 완료" in line for line in logs))
        meter.set_energy_threshold.assert_called_once()

    def test_failed_gain_adjustment_restores_original_setting(self):
        meter = Mock(card="USB", device=0)
        meter.mixer.side_effect = lambda action, name, *_: "Mono: Playback [on]" if (
            action, name) == ("sget", mic_calibrate.AGC) else ": values=3"
        low = mic_calibrate.SpeechLevels(-60, 1, -16, 0, -16)
        quiet = mic_calibrate.SpeechLevels(-60, 0)
        logs = []
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", side_effect=[0, 10]), \
                patch("modules.mic_calibrate.measure", side_effect=[low, quiet]):
            self.assertFalse(mic_calibrate.calibrate(progress=logs.append))
        meter.mixer.assert_any_call("cset", mic_calibrate.GAIN, "3")
        agc_calls = [command for command in meter.mixer.call_args_list if command.args[1] == mic_calibrate.AGC]
        self.assertEqual(agc_calls, [call("sget", mic_calibrate.AGC), call("sset", mic_calibrate.AGC, "off"),
                                     call("sset", mic_calibrate.AGC, "on")])
        self.assertTrue(any("복원" in line for line in logs))

    def test_cancelled_calibration_restores_agc(self):
        meter = Mock(card="USB", device=0)
        meter.mixer.side_effect = lambda action, name, *_: "Mono: Playback [on]" if (
            action, name) == ("sget", mic_calibrate.AGC) else ": values=3"
        cancel = threading.Event()

        def measure(*_args):
            cancel.set()
            return mic_calibrate.SpeechLevels(-60, 1, -6, 0, -6)

        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", return_value=0), \
                patch("modules.mic_calibrate.measure", side_effect=measure):
            self.assertFalse(mic_calibrate.run_calibration(progress=Mock(), cancel=cancel).ok)
        meter.mixer.assert_any_call("sset", mic_calibrate.AGC, "off")
        meter.mixer.assert_called_with("sset", mic_calibrate.AGC, "on")
        meter.set_energy_threshold.assert_not_called()


class PresentationTests(unittest.TestCase):
    def test_attach_matches_pdf_path_and_only_focuses_when_requested(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "발표.pdf"
            pdf.touch()
            focus = "browser"

            def xdotool(*args):
                nonlocal focus
                if args[0] == "search":
                    return "16\n17"
                if args[0] == "getwindowname":
                    return "발표.pdf - 2/3"
                if args[0] == "getwindowfocus":
                    return focus
                if args[:2] == ("windowactivate", "--sync"):
                    focus = args[2]
                    return ""
                raise AssertionError(args)

            presentation = Presentation()
            with patch("modules.presentation.sys.platform", "linux"), \
                    patch.dict(os.environ, {"DISPLAY": ":0"}), \
                    patch("modules.presentation.shutil.which", return_value="xdotool"), \
                    patch("modules.presentation.read_slides", return_value={2: "USB"}), \
                    patch.object(presentation, "_window_pdf",
                                 side_effect=lambda wid: pdf.resolve() if wid == "17" else pdf.parent / "other"), \
                    patch("modules.presentation.xd", side_effect=xdotool) as xd, \
                    patch("modules.presentation.subprocess.Popen") as popen:
                self.assertTrue(presentation.launch_or_attach(pdf))
                self.assertEqual(presentation.window, "17")
                self.assertEqual(presentation.snapshot()["current_page"], 2)
                self.assertEqual(focus, "browser")
                self.assertEqual(presentation.visible_page(), 2)
                xd.assert_any_call("windowactivate", "--sync", "17")
                popen.assert_not_called()

    def test_launch_when_no_matching_window_exists(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "slides.pdf"
            pdf.touch()
            def xdotool(*args):
                if args[0] == "search":
                    if not popen.called:
                        raise subprocess.CalledProcessError(1, "xdotool")
                    return "25"
                return "slides.pdf - 1/3"
            presentation = Presentation()
            with patch("modules.presentation.sys.platform", "linux"), \
                    patch.dict(os.environ, {"DISPLAY": ":0"}), \
                    patch("modules.presentation.shutil.which", return_value="xdotool"), \
                    patch("modules.presentation.read_slides", return_value={1: "시작", 2: "내용", 3: "끝"}), \
                    patch.object(presentation, "_window_pdf", return_value=pdf.resolve()), \
                    patch("modules.presentation.xd", side_effect=xdotool), \
                    patch("modules.presentation.subprocess.Popen") as popen:
                popen.return_value.poll.return_value = None
                self.assertTrue(presentation.launch_or_attach(pdf))
                self.assertEqual(popen.call_args.args[0], ["mupdf-gl", str(pdf.resolve())])
                self.assertEqual(presentation.visible_page(require_focus=False), 1)

    def test_failed_pdf_switch_preserves_previous_window_and_index(self):
        with TemporaryDirectory() as folder:
            old_pdf, new_pdf = (Path(folder) / name for name in ("old.pdf", "new.pdf"))
            old_pdf.touch()
            new_pdf.touch()
            presentation = Presentation()
            old_slides = {1: "처음", 2: "기존 슬라이드", 3: "끝"}
            with patch("modules.presentation.sys.platform", "linux"), \
                    patch.dict(os.environ, {"DISPLAY": ":0"}), \
                    patch("modules.presentation.shutil.which", return_value="xdotool"), \
                    patch("modules.presentation.read_slides", side_effect=[old_slides, OSError(), {1: "새 슬라이드"}]), \
                    patch.object(presentation, "_find_window", side_effect=[("17", 3), None]), \
                    patch.object(presentation, "_launch_window", return_value=None), \
                    patch("modules.presentation.xd", return_value="old.pdf - 2/3"):
                self.assertTrue(presentation.launch_or_attach(old_pdf))
                original_state, index = presentation.snapshot(), presentation.index
                for _ in range(2):  # 텍스트 추출 실패, 창 확보 실패
                    self.assertFalse(presentation.launch_or_attach(new_pdf))
                    self.assertEqual(presentation.snapshot(), original_state)
                    self.assertIs(presentation.slides, old_slides)
                    self.assertIs(presentation.index, index)

    def test_large_slide_index_uses_lexical_candidates(self):
        index = SlideIndex({page: "공통 제목" for page in range(1, 62)} | {15: "USB 마이크\n샘플링"})
        self.assertFalse(index.catalog)
        self.assertEqual(list(index.candidates("USB 마이크 쪽 보여줘")), [15])
