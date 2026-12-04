import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from queue import Queue
import struct
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decision import DecisionResult, GeminiDecisionEngine
from modules import audio
from modules.alsa_meter import MicStreamStats
from modules.gpio import FALLING, GPIOEvent, RISING
from modules.presentation import SlideIndex
from pipeline import STALE_MESSAGE, VoiceCommandController, VoiceJob, check_drivers

if __package__:
    from .test_modules import kernel_window_stats
else:
    from test_modules import kernel_window_stats


class FakePresentation:
    window = "17"

    def __init__(self):
        self.page = 2
        self.page_count = 5
        self.index = SlideIndex({1: "개요", 2: "GPIO", 3: "USB Audio", 4: "타이머", 5: "질문"})

    def snapshot(self):
        return {"pdf": "slides.pdf", "window_id": self.window, "page_count": self.page_count,
                "current_page": self.page, "recent_pages": [self.page]}

    def visible_page(self, require_focus=True):
        return self.page

    def wait_for_page_update(self, before, command):
        pass

    def send(self, command):
        if command == "NEXT":
            self.page = min(self.page_count, self.page + 1)
        elif command == "PREVIOUS":
            self.page = max(1, self.page - 1)
        elif type(command) is int:
            self.page = command
        return True


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("modules.vad.find_vad_model", return_value=None))
        self.presentation = FakePresentation()
        self.keyboard = Mock()
        self.keyboard.send_command.side_effect = self.presentation.send
        self.recognizer = Mock()
        self.engine = Mock()
        self.selector = Mock()
        self.controller = VoiceCommandController(
            presentation=self.presentation, keyboard=self.keyboard, decision_engine=self.engine,
            recognizer=self.recognizer, slide_selector=self.selector,
        )
        self.addCleanup(self.controller.stop)
        self.events = []
        self.controller.subscribe(self.events.append)

    def test_text_system1_to_tool_and_snapshot(self):
        post = Mock(return_value={"answers": {"action": {"choice": "go_to_page"}, "page": {"choice": "p0"}}})
        self.controller.decision = GeminiDecisionEngine(self.controller.registry, post=post)

        self.assertTrue(self.controller.run_text_command("오 쪽으로").ok)
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot["current_page"], 5)
        self.assertEqual(snapshot["last_decision"]["tool_id"], 5)
        self.assertEqual(snapshot["last_tool"]["value"], 5)
        self.assertIsNone(snapshot["last_stt"])
        self.assertEqual([ev["type"] for ev in self.events], ["input", "decision", "tool"])
        json.dumps(snapshot)

    def test_button_thread_dispatches_click_and_double_click(self):
        edges = Queue()
        edges.close = Mock()
        now = time.monotonic_ns() - 2_000_000_000
        sequence = [(RISING, 0), (FALLING, 50), (RISING, 400), (FALLING, 450),
                    (RISING, 500), (FALLING, 550)]
        for seq, (edge, ms) in enumerate(sequence, 1):
            edges.put(GPIOEvent(17, edge, now + ms * 1_000_000, seq))
        both_done = threading.Event()

        def tool_event(event):
            if event["type"] == "tool" and event["data"]["tool_name"] == "previous_slide":
                both_done.set()

        self.controller.subscribe(tool_event)
        with patch("pipeline.gpio.ButtonEvents", return_value=edges), \
                patch("pipeline.gpio.GpioOutput", side_effect=OSError("GPIO unavailable")):
            self.assertTrue(self.controller.start())
            self.assertFalse(self.controller.start())
            self.assertTrue(both_done.wait(2))
            threads = self.controller._threads.copy()
            self.assertTrue(self.controller.stop())
        self.assertEqual(self.keyboard.send_command.call_args_list, [call("NEXT"), call("PREVIOUS")])
        self.assertEqual(self.controller.nav_seq, 2)
        self.engine.decide.assert_not_called()
        self.recognizer.recognize.assert_not_called()
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        edges.close.assert_called_once()

    def test_start_keeps_session_window_then_uses_saved_pdf_if_it_is_gone(self):
        saved_pdf = Path("saved.pdf")
        self.controller.settings.pdf_path = saved_pdf
        edges = Queue()
        edges.close = Mock()
        with patch("pipeline.gpio.ButtonEvents", return_value=edges), \
                patch.object(self.controller, "open_pdf", return_value=True) as open_pdf:
            self.assertTrue(self.controller.start())
            self.assertTrue(self.controller.stop())
            open_pdf.assert_not_called()
            self.presentation.page = None
            self.assertTrue(self.controller.start())
            self.assertTrue(self.controller.stop())
            open_pdf.assert_called_once_with(saved_pdf)

    def test_voice_worker_recognizes_pcm_and_executes_tool(self):
        self.recognizer.recognize.return_value = "첫 장 보여 줘"
        self.engine.decide.return_value = DecisionResult(3, "first_slide")
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, level=4000)
            with ThreadPoolExecutor() as pool:
                stop = threading.Event()
                jobs = Queue()
                jobs.put(self.voice_job(path))
                done = threading.Event()
                self.controller.subscribe(lambda e: done.set() if e["type"] == "tool" else None)
                worker = pool.submit(self.controller.voice_worker, jobs, stop)
                try:
                    self.assertTrue(done.wait(2))
                finally:
                    stop.set()
                    worker.result(timeout=2)
            self.assertFalse(path.exists())
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot["last_stt"]["text"], "첫 장 보여 줘")
        self.assertEqual(snapshot["last_tool"]["source"], "voice")
        self.assertGreaterEqual(snapshot["last_tool"]["after_release_ms"], 0)
        self.keyboard.send_command.assert_called_once_with(1)

    def test_ptt_records_until_release_and_reads_fresh_mic_stats(self):
        edges = Queue()
        edges.close = Mock()
        edges.put(GPIOEvent(17, RISING, time.monotonic_ns() - 300_000_000, 1))
        led = Mock()
        ready, done = threading.Event(), threading.Event()
        led.write.side_effect = lambda active: ready.set() if active else None
        process = Mock()
        process.poll.return_value = None

        def record(path, device):
            path.write_bytes(self.voice_pcm(4000))
            return process

        previous = MicStreamStats(3, 0, 0, 0, 0, 0, 0, 0)
        current = MicStreamStats(4, 8000, 25, 21, 0, 10000, 0, 16000)
        meter = Mock(available=True)
        meter.read_stats.side_effect = [previous, current]
        self.recognizer.recognize.return_value = "첫 장"
        self.engine.decide.return_value = DecisionResult(3, "first_slide")
        self.controller.subscribe(lambda e: done.set() if e["type"] == "tool" else None)
        with patch("pipeline.gpio.ButtonEvents", return_value=edges), \
                patch("pipeline.gpio.GpioOutput", return_value=led), \
                patch("pipeline.AlsaStreamMeter", return_value=meter), \
                patch("pipeline.audio.start_recording", side_effect=record), \
                patch("pipeline.audio.stop_recording", return_value=0) as end:
            try:
                self.assertTrue(self.controller.start())
                self.assertTrue(ready.wait(2))
                edges.put(GPIOEvent(17, FALLING, time.monotonic_ns(), 2))
                self.assertTrue(done.wait(2))
            finally:
                self.controller.stop()
        end.assert_called_once_with(process, .20)
        self.assertEqual(led.write.call_args_list, [call(True), call(False)])
        self.assertEqual(self.controller.snapshot()["mic_stats"]["capture_seq"], 4)
        self.keyboard.send_command.assert_called_once_with(1)

    def test_ptt_reads_stats_once_at_startup_and_after_each_recording(self):
        edges, jobs, stop = Mock(), Queue(), threading.Event()
        process = Mock(poll=Mock(return_value=None))
        reader = Mock(check_released=Mock(return_value=True))
        operations = Mock()
        previous = MicStreamStats(3, 0, 0, 0, 0, 0, 0, 0)
        fresh = MicStreamStats(4, 8000, 25, 20, 0, 10000, 0, 16000)
        failed = MicStreamStats(5, 1600, 5, 0, 0, 0, 0, 16000)
        latest = MicStreamStats(6, 8000, 25, 22, 0, 10000, 0, 16000)
        operations.read_stats.side_effect = [previous, fresh, None, fresh, failed, failed, latest]
        statuses = [0, 0, 0, 1, 0, 0]
        operations.stop_recording.side_effect = statuses
        actions = iter(["PTT_START"] * len(statuses))

        def next_action(stop_event):
            action = next(actions, None)
            if action is None:
                stop_event.set()
            return action

        def start_recording(path, device):
            path.write_bytes(self.voice_pcm(4000))
            return process

        reader.next_action.side_effect = next_action
        operations.start_recording.side_effect = start_recording
        with TemporaryDirectory() as folder, \
                patch("pipeline.GestureReader", return_value=reader), \
                patch("pipeline.gpio.GpioOutput"), \
                patch("pipeline.audio.start_recording", operations.start_recording), \
                patch("pipeline.audio.stop_recording", operations.stop_recording):
            directory = Path(folder)
            self.controller._buttons(edges, jobs, stop, directory, operations)
            self.assertFalse((directory / "utterance-4.pcm").exists())

        expected_calls = [call.read_stats()]
        for index in range(1, len(statuses) + 1):
            expected_calls.extend([
                call.start_recording(directory / f"utterance-{index}.pcm", self.controller.settings.alsa_device),
                call.stop_recording(process, .20),
                call.read_stats(),
            ])
        self.assertEqual(operations.mock_calls, expected_calls)
        queued = [jobs.get_nowait() for _ in range(jobs.qsize())]
        self.assertEqual([job.stats for job in queued], [fresh, None, None, None, latest])
        self.assertEqual([job.single_capture for job in queued], [True, False, False, False, True])

    def test_unconfirmed_capture_sequence_keeps_speech_in_recorded_pcm(self):
        stats = MicStreamStats(10, 8000, 25, 0, 0, 0, 0, 16000, 0)
        cases = {
            "overrun": (8, stats),
            "overrun with no frames after restart": (8, replace(stats, pcm_frames=0, total_windows=0)),
            "unknown previous sequence": (None, stats),
        }
        self.recognizer.recognize.return_value = ""
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, 4000)
            for name, (last_capture_seq, capture_stats) in cases.items():
                with self.subTest(case=name):
                    jobs, stop = Queue(), threading.Event()
                    self.recognizer.recognize.reset_mock()
                    with patch.object(self.controller, "_record", return_value=(True, time.monotonic(), capture_stats)):
                        capture_seq = self.controller._queue_recording(path, None, None, None, jobs, stop, last_capture_seq)
                    job = jobs.get_nowait()
                    self.assertEqual(capture_seq, capture_stats.capture_seq)
                    self.assertIs(job.single_capture, False)

                    self.controller._process_voice(job, stop)

                    self.recognizer.recognize.assert_called_once()
                    self.assertNotIn("skipped", self.controller.snapshot()["last_stt"])

    def test_fast_release_preserves_pcm_written_during_recorder_stop(self):
        reader = Mock()
        reader.check_released.return_value = True
        process = Mock(poll=Mock(return_value=None))
        jobs = Queue()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "quick.pcm"

            def finish(_process, _tail):
                path.write_bytes(b"\0\0" * 3200)
                return 0

            with patch("pipeline.audio.start_recording", return_value=process), \
                    patch("pipeline.audio.stop_recording", side_effect=finish) as stop:
                self.controller._queue_recording(path, reader, None, None, jobs, threading.Event(), None)
            job = jobs.get_nowait()
            self.assertEqual(job.path, path)
            self.assertIsNotNone(job.released_at)
            self.assertTrue(path.is_file())
        stop.assert_called_once_with(process, .20)
        reader.wait_release.assert_not_called()

    def test_recording_tail_cannot_pass_five_second_cap(self):
        reader = Mock()
        reader.check_released.return_value = True
        process = Mock(poll=Mock(return_value=None))
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, 4000)
            with patch("pipeline.audio.start_recording", return_value=process), \
                    patch("pipeline.audio.stop_recording", return_value=0) as finish, \
                    patch("pipeline.time.monotonic", side_effect=[100.0, 104.94, 104.95]):
                result = self.controller._record(path, reader, None, None, threading.Event(), None)
        self.assertEqual(result, (True, 104.94, None))
        self.assertAlmostEqual(finish.call_args.args[1], .05)
        reader.wait_release.assert_not_called()

    def test_recording_cap_queues_valid_capture_before_waiting_for_release(self):
        reader = Mock()
        reader.check_released.return_value = False
        process = Mock(poll=Mock(return_value=None))
        stop = threading.Event()
        jobs = Queue()
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, 4000)

            def release(_stop):
                job = jobs.get_nowait()
                self.assertEqual(job.path, path)
                self.assertIsNone(job.released_at)
                self.assertTrue(path.is_file())

            reader.wait_release.side_effect = release
            with patch("pipeline.audio.start_recording", return_value=process), \
                    patch("pipeline.audio.stop_recording", return_value=0) as finish, \
                    patch("pipeline.time") as clock:
                clock.time.side_effect = time.time
                clock.monotonic.side_effect = [100.0, 105.0]
                self.controller._queue_recording(path, reader, None, None, jobs, stop, None)
        finish.assert_called_once_with(process, 0)
        reader.wait_release.assert_called_once_with(stop)

    def test_system1_voice_result_is_stale_even_if_buttons_return_to_same_page(self):
        started, finish = threading.Event(), threading.Event()

        def decide(text, state):
            started.set()
            finish.wait(2)
            return DecisionResult(5, "go_to_page", 5)

        self.engine.decide.side_effect = decide
        self.recognizer.recognize.return_value = "5쪽 보여 줘"
        stop = threading.Event()
        jobs = Queue()
        stale = threading.Event()
        self.controller.subscribe(lambda e: stale.set() if e["type"] == "tool"
                                  and e["data"]["source"] == "voice" else None)
        with TemporaryDirectory() as folder, ThreadPoolExecutor() as pool:
            jobs.put(self.voice_job(self.write_pcm(folder, level=4000)))
            worker = pool.submit(self.controller.voice_worker, jobs, stop)
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(self.controller.handle_button("NEXT").ok)
                self.assertTrue(self.controller.handle_button("PREVIOUS").ok)
                self.assertEqual(self.presentation.page, 2)
                finish.set()
                self.assertTrue(stale.wait(2))
            finally:
                finish.set()
                stop.set()
                worker.result(timeout=2)
        self.assertEqual(self.controller.snapshot()["last_tool"]["message"], STALE_MESSAGE)
        self.assertEqual(self.keyboard.send_command.call_args_list, [call("NEXT"), call("PREVIOUS")])

    def test_recorded_voice_job_rejects_page_or_timer_change_in_queue(self):
        stats = MicStreamStats(8, 8000, 25, 0, 0, 0, 0, 16000, 0)
        cases = {"page": STALE_MESSAGE, "timer": "명령 처리 생략 · 녹음 이후 타이머 상태가 바뀌었습니다."}
        with TemporaryDirectory() as folder, patch("pipeline.audio.read_samples") as read_samples:
            for change, message in cases.items():
                with self.subTest(change=change):
                    path = self.write_pcm(folder, level=0)
                    jobs, stop = Queue(), threading.Event()
                    with patch.object(self.controller, "_record", return_value=(True, time.monotonic(), stats)):
                        self.controller._queue_recording(path, None, None, None, jobs, stop, stats.capture_seq - 1)
                    job = jobs.get_nowait()
                    self.assertIs(job.single_capture, True)
                    self.assertEqual(job.presentation_state["current_page"], self.presentation.page)
                    self.assertEqual(job.timer_revision, self.controller.timer.snapshot()["revision"])
                    if change == "page":
                        self.presentation.page += 1  # MuPDF에서 직접 넘겼으므로 nav_seq는 그대로다.
                    else:
                        self.controller.run_manual_tool("set_timer", 90)
                    self.events.clear()
                    result = self.controller._process_voice(job, stop)
                    self.assertFalse(result.ok)
                    self.assertEqual(result.message, message)
                    self.assertEqual([event["type"] for event in self.events], ["input", "mic_stats", "tool"])
                    self.assertIsNone(self.controller.snapshot()["last_stt"])
        read_samples.assert_not_called()
        self.engine.decide.assert_not_called()
        self.keyboard.send_command.assert_not_called()

    def test_page_change_during_pcm_read_cancels_voice_timer_command(self):
        self.recognizer.recognize.return_value = "타이머 90초로 설정"
        self.engine.decide.return_value = DecisionResult(10, "set_timer", 90)
        read_pcm = audio.read_samples

        def read_and_change_page(path):
            samples = read_pcm(path)
            self.presentation.page += 1
            return samples

        with TemporaryDirectory() as folder, patch("pipeline.audio.read_samples", side_effect=read_and_change_page):
            job = self.voice_job(self.write_pcm(folder, 4000))
            result = self.controller._process_voice(job, threading.Event())

        self.assertEqual(self.controller.timer.snapshot()["revision"], job.timer_revision)
        self.assertFalse(result.ok)
        self.assertEqual(result.message, STALE_MESSAGE)
        self.assertEqual([event["type"] for event in self.events], ["input", "mic_stats", "tool"])
        self.recognizer.recognize.assert_not_called()
        self.engine.decide.assert_not_called()

    def test_button_runs_while_system2_waits_and_search_does_not_move_page(self):
        started, finish = threading.Event(), threading.Event()

        def select(text, candidates):
            started.set()
            finish.wait(2)
            return 3, {"stage": "system2", "ms": 15}

        self.engine.decide.return_value = DecisionResult(9, "find_slide_by_content")
        self.selector.choose_slide.side_effect = select
        with ThreadPoolExecutor() as pool:
            search = pool.submit(self.controller.run_text_command, "USB 마이크 나오는 쪽")
            try:
                self.assertTrue(started.wait(2))
                button = pool.submit(self.controller.handle_button, "PREVIOUS")
                self.assertTrue(button.result(timeout=1).ok)
            finally:
                finish.set()
            outcome = search.result(timeout=2)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.message, STALE_MESSAGE)
        self.assertEqual(outcome.details["raw_calls"][0]["stage"], "system2")
        self.keyboard.send_command.assert_called_once_with("PREVIOUS")

    def test_external_page_change_rejects_decision(self):
        def decide(text, state):
            self.presentation.page = 3
            return DecisionResult(5, "go_to_page", 5)

        self.engine.decide.side_effect = decide
        self.assertEqual(self.controller.run_text_command("5쪽으로").message, STALE_MESSAGE)
        self.keyboard.send_command.assert_not_called()

    def test_kernel_zero_active_windows_still_sends_cropped_pcm_to_stt(self):
        # Five pairs of ±500 samples per 20 ms window give an AC RMS of about 88.
        quiet = (struct.pack("<2h", 500, -500) + b"\0\0" * 62) * 50
        pcm = b"\0\0" * 4800 + quiet + b"\0\0" * 8000
        frames = list(struct.iter_unpack("<h", pcm))
        window_frames = audio.SAMPLE_RATE // 50
        windows = [frames[start:start + window_frames] for start in range(0, len(frames), window_frames)]
        active, longest = kernel_window_stats(windows, threshold=10737)
        peak = max(abs(sample) for (sample,) in frames)
        stats = MicStreamStats(8, len(frames), len(windows), active, 0, peak, 0, audio.SAMPLE_RATE, longest)
        self.assertEqual(stats.active_windows, 0)
        self.recognizer.recognize.return_value = ""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "quiet-voice.pcm"
            path.write_bytes(pcm)
            self.controller._process_voice(self.voice_job(path, stats, single_capture=True), threading.Event())
        self.recognizer.recognize.assert_called_once()
        recognized_samples = self.recognizer.recognize.call_args.args[0]
        self.assertEqual(len(recognized_samples), 17600)
        self.assertFalse(recognized_samples[:2400].any())
        self.assertFalse(recognized_samples[-2400:].any())
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot["mic_stats"]["active_windows"], 0)
        self.assertEqual(snapshot["mic_stats"]["stream_peak"], 500)
        self.assertEqual(snapshot["last_stt"]["vad_method"], "energy_fallback")
        self.assertEqual(snapshot["last_stt"]["speech_ms"], 200)
        self.assertEqual(snapshot["last_stt"]["cropped_ms"], 800)
        self.assertEqual(snapshot["last_stt"]["total_ms"], 1000)
        self.assertIn("latency_ms", snapshot["last_stt"])

    def test_kernel_silence_skips_pcm_read_vad_and_stt(self):
        min_duration = MicStreamStats(105, 6000, 6, 0, 0, 0, 0, 48000, 0)
        pi_silence = replace(min_duration, pcm_frames=28790, total_windows=29, stream_peak=147)
        cases = (min_duration, pi_silence, replace(min_duration, stream_peak=327),
                 replace(min_duration, stream_rate=44100, pcm_frames=5513))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "silent.pcm"
            path.write_bytes(b"\0" * 4000)
            for stats in cases:
                with self.subTest(stream_peak=stats.stream_peak, stream_rate=stats.stream_rate), \
                        patch("pipeline.audio.read_samples") as read_samples, \
                        patch.object(self.controller.speech_detector, "detect") as detect:
                    job = self.voice_job(path, stats, single_capture=True)
                    self.controller._process_voice(job, threading.Event())

                    read_samples.assert_not_called()
                    detect.assert_not_called()
                    self.recognizer.recognize.assert_not_called()
                    stt = self.controller.snapshot()["last_stt"]
                    self.assertEqual(stt["text"], "")
                    self.assertEqual(stt["skipped"], "입력이 너무 작아 음성 인식을 생략했습니다 (커널 AC 활성 0창) · "
                                                     "마이크에 가까이 대고 다시 말해 주세요.")
                    self.assertEqual(self.events[-1]["type"], "stt")
                    self.assertEqual(self.events[-1]["data"], stt)

    def test_kernel_silence_boundaries_still_send_pcm_to_vad_and_stt(self):
        stats = MicStreamStats(105, 28790, 29, 0, 0, 327, 0, 48000, 0)
        cases = {
            "no complete windows": replace(stats, total_windows=0),
            "unsupported stats": replace(stats, stream_rate=0),
            "active window": replace(stats, active_windows=1),
            "peak just above the cutoff": replace(stats, stream_peak=328),
            "one frame below minimum at 44.1 kHz": replace(stats, pcm_frames=5512, total_windows=6, stream_rate=44100),
            "missing stats": None,
        }
        self.recognizer.recognize.return_value = ""
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, 328)
            for name, capture_stats in cases.items():
                with self.subTest(case=name):
                    self.recognizer.recognize.reset_mock()
                    job = self.voice_job(path, capture_stats, single_capture=True)
                    self.controller._process_voice(job, threading.Event())

                    self.recognizer.recognize.assert_called_once()
                    stt = self.controller.snapshot()["last_stt"]
                    self.assertEqual(stt["vad_method"], "energy_fallback")
                    self.assertNotIn("skipped", stt)

    def test_pcm_validation_still_skips_short_or_fully_clipped_recordings(self):
        min_samples = int(audio.SAMPLE_RATE * audio.MIN_RECORDING_SECONDS)
        min_frames = int(48000 * audio.MIN_RECORDING_SECONDS)
        stats = MicStreamStats(105, min_frames - 1, 6, 0, 0, 0, 0, 48000, 0)
        clipped = replace(stats, pcm_frames=min_frames, clip_windows=6, stream_peak=32768,
                          stream_clipped=min_frames)
        cases = {
            "short": (stats, b"\0\0" * (min_samples - 1)),
            "short PCM with enough kernel frames": (replace(stats, pcm_frames=min_frames), b"\0" * 3840),
            "fully clipped": (clipped, struct.pack("<h", -32768) * min_samples),
        }
        with TemporaryDirectory() as folder, patch.object(self.controller.speech_detector, "detect") as detect:
            path = Path(folder) / "capture.pcm"
            for name, (capture_stats, pcm) in cases.items():
                with self.subTest(case=name), patch("pipeline.audio.read_samples", wraps=audio.read_samples) as read:
                    path.write_bytes(pcm)
                    job = self.voice_job(path, capture_stats, single_capture=True)
                    self.controller._process_voice(job, threading.Event())

                    read.assert_called_once_with(path)
                    self.assertEqual(self.events[-1]["type"], "stt")
                    stt = self.controller.snapshot()["last_stt"]
                    self.assertEqual(stt["skipped"], "녹음이 너무 짧거나 전체가 포화되었습니다.")
        detect.assert_not_called()
        self.recognizer.recognize.assert_not_called()

    def test_kernel_silence_stat_failure_falls_back_to_pcm_read(self):
        stats = MicStreamStats(105, 6000, 6, 0, 0, 0, 0, 48000, 0)
        with TemporaryDirectory() as folder, patch("pipeline.audio.read_samples", wraps=audio.read_samples) as read:
            path = Path(folder) / "missing.pcm"
            job = self.voice_job(path, stats, single_capture=True)
            with self.assertRaises(FileNotFoundError):
                self.controller._process_voice(job, threading.Event())

        read.assert_called_once_with(path)

    def test_supported_kernel_with_zero_pcm_frames_blocks_vad(self):
        stats = MicStreamStats(8, 0, 0, 0, 0, 0, 0, 16000)
        with patch("pipeline.audio.read_samples") as read_samples:
            job = self.voice_job(Path("no-frames.pcm"), stats, single_capture=True)
            self.controller._process_voice(job, threading.Event())
        read_samples.assert_not_called()
        self.recognizer.recognize.assert_not_called()
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot["mic_stats"]["pcm_frames"], 0)
        self.assertIn("PCM 프레임", snapshot["last_stt"]["skipped"])

    def test_silent_pcm_skip_includes_vad_summary(self):
        with TemporaryDirectory() as folder:
            self.controller._process_voice(self.voice_job(self.write_pcm(folder, 0)), threading.Event())
        self.recognizer.recognize.assert_not_called()
        stt = self.controller.snapshot()["last_stt"]
        self.assertIn("발화를", stt["skipped"])
        self.assertEqual((stt["vad_method"], stt["speech_ms"], stt["total_ms"]), ("energy_fallback", 0, 500))

    def test_punctuation_only_transcripts_never_trigger_decision(self):
        with TemporaryDirectory() as folder:
            for text in (".", "?", "...", "?! …"):
                with self.subTest(text=text):
                    self.recognizer.recognize.return_value = text
                    path = self.write_pcm(folder, 4000)
                    self.controller._process_voice(self.voice_job(path), threading.Event())
                    self.assertEqual(self.controller.snapshot()["last_stt"]["text"], text)
        self.engine.decide.assert_not_called()
        self.assertIsNone(self.controller.snapshot()["last_tool"])

    def test_missing_kernel_stats_clear_previous_capture_and_emit_null(self):
        stats = MicStreamStats(3, 8000, 25, 15, 0, 1000, 0, 16000)
        with TemporaryDirectory() as folder:
            path = self.write_pcm(folder, 0)
            self.controller._process_voice(self.voice_job(path, stats), threading.Event())
            self.assertIsNone(self.controller.snapshot()["mic_stats"]["max_run_ms"])
            self.controller._process_voice(self.voice_job(path), threading.Event())
        self.assertIsNone(self.controller.snapshot()["mic_stats"])
        mic_events = [event["data"] for event in self.events if event["type"] == "mic_stats"]
        self.assertEqual(len(mic_events), 2)
        self.assertEqual(mic_events[0]["capture_seq"], 3)
        self.assertIsNone(mic_events[1])

    def test_clipping_reports_warning_and_retains_usable_speech(self):
        self.recognizer.recognize.return_value = ""
        stats = MicStreamStats(9, 8000, 25, 20, 4, 32768, 50, 16000, 17)
        with TemporaryDirectory() as folder:
            job = self.voice_job(self.write_pcm(folder, 4000), stats)
            self.controller._process_voice(job, threading.Event())
        self.assertTrue(any("포화" in ev["data"].get("message", "") for ev in self.events))
        self.recognizer.recognize.assert_called_once()
        mic = self.controller.snapshot()["mic_stats"]
        self.assertEqual((mic["max_run_windows"], mic["max_run_ms"]), (17, 340))

    def test_driver_status_uses_gpio_and_mic_stream_stats(self):
        for gpio, mic in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(gpio=gpio, mic=mic), patch("pipeline.gpio.output_available", return_value=gpio):
                meter = Mock(available=mic)
                self.assertEqual(check_drivers(meter=meter), {"available": gpio or mic, "gpio_output": gpio,
                                                              "mic_stream_stats": mic})
                self.assertEqual(meter.mock_calls, [])

    def test_manual_timer_works_without_drivers_and_unsubscribes(self):
        controller = VoiceCommandController()
        received = []
        unsubscribe = controller.subscribe(received.append)
        self.assertTrue(controller.run_manual_tool("set_timer", 120).ok)
        unsubscribe()
        self.assertTrue(controller.run_manual_tool("start_timer").ok)
        self.assertEqual([event["type"] for event in received], ["input", "tool"])
        self.assertEqual(controller.snapshot()["timer"]["state"], "RUNNING")
        self.assertFalse(controller.run_manual_tool("next_slide").ok)

    def voice_job(self, path, stats=None, *, single_capture=False):
        nav_seq, state, revision = self.controller._command_state()
        return VoiceJob(path, nav_seq, state, revision, time.monotonic(), stats, single_capture=single_capture)

    def write_pcm(self, folder, level):
        path = Path(folder) / "utterance.pcm"
        path.write_bytes(self.voice_pcm(level))
        return path

    @staticmethod
    def voice_pcm(level):
        silence = b"\0\0" * 1600
        return silence + struct.pack("<hh", level, -level) * 2400 + silence
