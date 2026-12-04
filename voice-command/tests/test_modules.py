from dataclasses import replace
import os
from pathlib import Path
from queue import Queue
import signal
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
from modules.alsa_meter import AlsaStreamMeter, MicStreamStats, parse_alsa_target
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

    def test_quiet_pcm_survives_read_and_preserves_dc(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "quiet.pcm"
            path.write_bytes(np.tile(np.array([90, 110], dtype="<i2"), 1000).tobytes())
            samples = audio.read_samples(path)
            self.assertEqual(samples.dtype, np.float32)
            np.testing.assert_array_equal(samples, np.tile([90, 110], 1000) / 32768)
            path.write_bytes(path.read_bytes()[:-2])
            self.assertIsNone(audio.read_samples(path))

    def test_only_app_sent_sigint_allows_expected_arecord_exit(self):
        cases = (
            (True, 1, b"", 0),
            (True, 1, b" \n", 0),
            (True, 1, b"Interrupted system call", 0),
            (True, -signal.SIGINT, b"", 0),
            (True, 1, b"I/O error", 1),
            (False, 1, b"", 1),
            (False, 1, b"Interrupted system call", 1),
            (False, -signal.SIGINT, b"", -signal.SIGINT),
        )
        for running, status, stderr, expected in cases:
            with self.subTest(running=running, status=status, stderr=stderr):
                process = Mock(returncode=status)
                process.poll.return_value = None if running else status
                process.communicate.return_value = (None, stderr)
                self.assertEqual(audio.stop_recording(process), expected)
                if running:
                    process.send_signal.assert_called_once_with(signal.SIGINT)
                else:
                    process.send_signal.assert_not_called()

    def test_forced_recorder_kill_keeps_error_status(self):
        process = Mock(returncode=1)
        process.poll.return_value = None
        process.communicate.side_effect = [subprocess.TimeoutExpired("arecord", 1), (None, b"")]
        self.assertEqual(audio.stop_recording(process), 1)
        process.send_signal.assert_called_once_with(signal.SIGINT)
        process.kill.assert_called_once()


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


def kernel_window_stats(windows, threshold):
    """Reference for the integer comparison and consecutive-window counters."""
    active = current = longest = 0
    for window in windows:
        n = len(window)
        ac = max(n * sum(x * x for x in channel) - sum(channel) ** 2 for channel in zip(*window))
        if ac >= n * n * threshold:
            active += 1
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return active, longest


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
            self.assertTrue(meter.available)
            stats = meter.read_stats()
            self.assertTrue(stats.supported)
            self.assertEqual(stats.active_windows, 20)
            self.assertEqual((stats.max_run_windows, stats.max_run_ms), (None, None))
            command.return_value = output + ",11"
            updated = meter.read_stats()
            self.assertEqual((updated.max_run_windows, updated.max_run_ms), (11, 220))
            self.assertEqual(vars(stats), {**vars(updated), "max_run_windows": None})
            command.return_value = output + ",0"
            zero_run = meter.read_stats()
            self.assertEqual((zero_run.max_run_windows, zero_run.max_run_ms), (0, 0))
            self.assertEqual(command.call_args.args[0],
                             ["amixer", "-c", "USB", "cget", "iface=PCM,name=Mic Stream Stats,device=2"])
            self.assertTrue(meter.set_energy_threshold(9664))
            self.assertEqual(command.call_args.args[0],
                             ["amixer", "-c", "USB", "cset", "iface=PCM,name=Mic Energy Threshold,device=2", "9664"])

    def test_kernel_ac_variance_at_96khz_and_longest_active_run(self):
        # Stereo at 96 kHz, with all speech energy in the right channel.
        n = 1920
        dc = [(100, 16384)] * n
        just_below = [(100, 16384 + 7), (100, 16384 - 7)] * (n // 2)
        at_threshold = [(100, 16384 + 8), (100, 16384 - 8)] * (n // 2)
        full_swing = [(100, -32768), (100, 32767)] * (n // 2)
        self.assertEqual(kernel_window_stats([dc, just_below], 64), (0, 0))
        windows = [at_threshold, full_swing, dc, at_threshold, at_threshold, full_swing, just_below, at_threshold]
        self.assertEqual(kernel_window_stats(windows, 64), (6, 3))
        self.assertLess(n * sum(right * right for _, right in full_swing), 1 << 64)


class MicCalibrationTests(unittest.TestCase):
    def test_pcm_20ms_analysis(self):
        quiet = np.full(mic_calibrate.RATE, 16, dtype="<i2")
        speech = np.tile(np.array([16384, -16384], dtype="<i2"), mic_calibrate.RATE // 2)
        levels = mic_calibrate.analyze_pcm(quiet.tobytes() + speech.tobytes())
        self.assertAlmostEqual(levels.peak_dbfs, -6.02, places=2)
        self.assertEqual(levels.speech_seconds, 1)
        self.assertEqual(levels.clip_percent, 0)
        self.assertIsNone(mic_calibrate.analyze_pcm(quiet.tobytes() * 2).peak_dbfs)
        with self.assertRaises(ValueError):
            mic_calibrate.analyze_pcm(b"")

    def test_constant_pcm_is_not_speech(self):
        for level in (100, 16384):
            with self.subTest(level=level):
                pcm = np.full(2 * mic_calibrate.RATE, level, dtype="<i2").tobytes()
                levels = mic_calibrate.analyze_pcm(pcm)
                self.assertEqual(levels.speech_seconds, 0)
                self.assertIsNone(levels.peak_dbfs)

    def test_calibration_uses_ac_speech_peak_and_raw_headroom_and_clipping(self):
        rate = mic_calibrate.RATE
        quiet = np.full(rate, 16384, dtype="<i2")
        speech = np.tile(np.array([16384, 32767], dtype="<i2"), rate // 2)
        levels = mic_calibrate.analyze_pcm(quiet.tobytes() + speech.tobytes())
        self.assertEqual(levels.speech_seconds, 1)
        self.assertAlmostEqual(levels.peak_dbfs, -12.04, places=2)
        self.assertAlmostEqual(levels.max_dbfs, 0, places=2)
        self.assertEqual(levels.clip_percent, 50)

    def test_background_warning_checks_relative_and_absolute_noise(self):
        rate, frame = mic_calibrate.RATE, mic_calibrate.FRAME_SAMPLES
        pcm = np.tile(np.array([10, -10], dtype="<i2"), 5 * rate // 2)
        pcm[:8 * frame:2] = 30
        pcm[1:8 * frame:2] = -30
        self.assertFalse(mic_calibrate.analyze_pcm(pcm.tobytes()).noise_unstable)
        pcm[:8 * frame:2] = 1000
        pcm[1:8 * frame:2] = -1000
        pcm[rate::2] = 16384
        pcm[rate + 1::2] = -16384
        before = MicStreamStats(0, 0, 0, 0, 0, 0, 0, 0, 0)
        after = MicStreamStats(1, 240000, 250, 200, 0, 16384, 0, rate, 200)
        meter = Mock()
        meter.read_stats.side_effect = [before, after]
        logs = []
        with patch("modules.mic_calibrate.capture_pcm", return_value=pcm.tobytes()):
            levels = mic_calibrate.measure(meter, "hw:USB,0", logs.append)
        self.assertTrue(levels.noise_unstable)
        self.assertTrue(any("배경 소음이 불안정" in log for log in logs))

    def test_measure_accepts_extra_usb_frames_and_reads_stats_around_capture(self):
        after = MicStreamStats(2, 240960, 251, 100, 1, 16384, 3, mic_calibrate.RATE, 20)
        levels = mic_calibrate.SpeechLevels(-60, 1)
        for before in (None, replace(after, capture_seq=1)):
            with self.subTest(before=before):
                meter = Mock()
                meter.read_stats.side_effect = [before, after]
                logs = []
                progress = logs.append
                with patch("modules.mic_calibrate.capture_pcm", return_value=b"pcm") as capture, \
                        patch("modules.mic_calibrate.analyze_pcm", return_value=levels):
                    meter.attach_mock(capture, "capture_pcm")
                    self.assertEqual(mic_calibrate.measure(meter, "hw:USB,0", progress), levels)
                self.assertEqual(meter.mock_calls, [call.read_stats(), call.capture_pcm("hw:USB,0", progress, None),
                                                    call.read_stats()])
                self.assertIn("드라이버 측정 · 최대 입력 50.0% · 전체 잘림 3/240960", logs)

    def test_measure_rejects_missing_stale_unsupported_or_short_stats(self):
        before = MicStreamStats(1, 240000, 250, 100, 0, 16384, 0, mic_calibrate.RATE, 20)
        fresh = replace(before, capture_seq=2)
        for after, error in ((None, "드라이버 통계"), (before, "드라이버 통계"),
                             (replace(fresh, stream_rate=0), "드라이버 통계"),
                             (replace(fresh, pcm_frames=239999), "239999 프레임")):
            with self.subTest(after=after):
                meter = Mock()
                meter.read_stats.side_effect = [before, after]
                with patch("modules.mic_calibrate.capture_pcm"), patch("modules.mic_calibrate.analyze_pcm") as analyze:
                    with self.assertRaisesRegex(ValueError, error):
                        mic_calibrate.measure(meter, "hw:USB,0", Mock())
                analyze.assert_not_called()

    def test_calibration_requires_mic_stream_stats_control(self):
        meter = Mock(available=False)
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter):
            result = mic_calibrate.run_calibration(progress=Mock())
        self.assertFalse(result.ok)
        self.assertIn("Mic Stream Stats", result.message)
        self.assertEqual(meter.mock_calls, [])

    def test_progress_callback_and_energy_threshold(self):
        meter = Mock(available=True, card="USB", device=0, set_energy_threshold=Mock(return_value=True))
        meter.mixer.return_value = ": values=0"
        too_loud = mic_calibrate.SpeechLevels(-60, 1, -6, 0, -6)
        target = mic_calibrate.SpeechLevels(-60, 1, -12, 0, -12)
        logs = []
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", side_effect=[0.0, -6.0]), \
                patch("modules.mic_calibrate.measure", side_effect=[too_loud, target]) as measure:
            result = mic_calibrate.run_calibration(progress=logs.append)
        self.assertTrue(result.ok)
        self.assertEqual(result.peak_dbfs, -12)
        self.assertTrue(result.threshold_applied)
        self.assertGreater(result.energy_threshold, 0)
        self.assertAlmostEqual(result.noise_rms, .001)
        self.assertTrue(any("-15~-9 dBFS" in line for line in logs))
        self.assertTrue(any("보정 완료" in line for line in logs))
        self.assertEqual(measure.call_count, 2)
        meter.mixer.assert_any_call("--", "sset", "Mic", "-6.00dB", "capture")
        meter.set_energy_threshold.assert_called_once()

    def test_failed_threshold_write_is_reported_as_gain_only(self):
        meter = Mock(available=True, card="USB", device=0, set_energy_threshold=Mock(return_value=False))
        meter.mixer.return_value = ": values=0"
        levels = mic_calibrate.SpeechLevels(-60, 1, -12, 0, -12)
        logs = []
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", return_value=0.0), \
                patch("modules.mic_calibrate.measure", return_value=levels):
            result = mic_calibrate.run_calibration(progress=logs.append)
        self.assertTrue(result.ok)
        self.assertFalse(result.threshold_applied)
        self.assertIsNone(result.energy_threshold)
        self.assertIn("게인 보정 완료 · 커널 임계치 적용 실패", result.message)
        self.assertIn(result.message, logs)

    def test_failed_gain_adjustment_restores_original_setting(self):
        meter = Mock(available=True, card="USB", device=0)
        meter.mixer.side_effect = lambda action, name, *_: "Mono: Playback [on]" if (
            action, name) == ("sget", mic_calibrate.AGC) else ": values=3"
        low = mic_calibrate.SpeechLevels(-60, 1, -16, 0, -16)
        quiet = mic_calibrate.SpeechLevels(-60, 0)
        logs = []
        with patch("modules.mic_calibrate.sys.platform", "linux"), \
                patch("modules.mic_calibrate.AlsaStreamMeter", return_value=meter), \
                patch("modules.mic_calibrate.gain_db", side_effect=[0, 4]), \
                patch("modules.mic_calibrate.measure", side_effect=[low, quiet]):
            self.assertFalse(mic_calibrate.calibrate(progress=logs.append))
        meter.mixer.assert_any_call("cset", mic_calibrate.GAIN, "3")
        agc_calls = [command for command in meter.mixer.call_args_list if command.args[1] == mic_calibrate.AGC]
        self.assertEqual(agc_calls, [call("sget", mic_calibrate.AGC), call("sset", mic_calibrate.AGC, "off"),
                                     call("sset", mic_calibrate.AGC, "on")])
        self.assertTrue(any("복원" in line for line in logs))

    def test_cancelled_calibration_restores_agc(self):
        meter = Mock(available=True, card="USB", device=0)
        meter.mixer.side_effect = lambda action, name, *_: "Mono: Playback [on]" if (
            action, name) == ("sget", mic_calibrate.AGC) else ": values=3"
        cancel = threading.Event()

        def measure(*_args):
            cancel.set()
            return mic_calibrate.SpeechLevels(-60, 1, -12, 0, -12)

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
