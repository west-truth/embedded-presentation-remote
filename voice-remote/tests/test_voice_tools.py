import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from timer_controller import PresentationTimer
from voice_tools import ROUTER_CONTEXT, Command, DecisionRejected, DecisionsClient, VoiceTools, choice


class ScriptedClient:
    def __init__(self):
        self.calls = []
        self.responses = []

    def ask(self, stage, media, context, questions):
        self.calls.append((stage, media, context, questions))
        return self.responses.pop(0)


class VoiceToolsTests(unittest.TestCase):
    def setUp(self):
        self.presentation = Mock()
        self.presentation.observe.return_value = (2, [3, 2])
        self.presentation.visible_page.return_value = 2
        self.presentation.pdf = Path('sample.pdf')
        self.presentation.slides = {1: '소개', 2: '기밀 슬라이드 내용', 3: '결과'}
        self.timer = PresentationTimer(clock=lambda: 0)
        self.client = ScriptedClient()
        self.tools = VoiceTools(self.presentation, self.timer, self.client)
        self.keyboard = Mock()
        self.keyboard.send_command.return_value = True
        self.media = {'type': 'audio', 'mime_type': 'audio/wav', 'data': 'unchanged'}

    def test_find_slide_sends_original_wav_and_isolates_context(self):
        self.client.responses = [{'tool': 'find_slide'}, {'page': '3'}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.wav'
            with wave.open(str(path), 'wb') as audio:
                audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                audio.writeframes(b'\0\x20\0\xe0' * 1600)
            command = self.tools.decide(path)
            original = path.read_bytes()

        route, find = self.client.calls
        self.assertEqual(route[0], 'select_tool')
        self.assertEqual(route[2], ROUTER_CONTEXT)
        self.assertEqual(set(route[2]), {'task'})
        self.assertEqual(set(route[3]), {'tool'})
        self.assertNotIn('기밀 슬라이드 내용', repr(route))
        self.assertEqual(find[0], 'find_slide')
        self.assertIs(find[1], route[1])
        self.assertEqual(base64.b64decode(find[1]['data']), original)
        self.assertEqual(find[2], {'document': 'sample.pdf', 'current_page': 2, 'recent_pages': [3, 2]})
        self.assertEqual(set(find[3]), {'page'})
        self.assertIn('기밀 슬라이드 내용', find[3]['page']['criteria']['2'])
        self.assertEqual(command, Command('go_to_page', 3, page_before=2))
        self.assertTrue(self.tools.execute(command, self.keyboard))
        self.keyboard.send_command.assert_called_once_with(3)

    def test_configure_timer_works_without_pdf_and_has_no_slide_context(self):
        self.presentation.observe.return_value = (None, [])
        self.timer.apply('set_timer', 60)
        self.client.responses = [{'tool': 'configure_timer'},
                                 {'operation': 'set_timer', 'minutes': '12', 'seconds': '30'}]
        command = self.tools._decide(self.media)
        route, configure = self.client.calls
        self.assertEqual(route[2], ROUTER_CONTEXT)
        self.assertEqual(set(route[2]), {'task'})
        self.assertEqual(configure[0], 'configure_timer')
        self.assertIs(configure[1], route[1])
        self.assertEqual(configure[2], {'state': 'PAUSED', 'configured_seconds': 60, 'remaining_seconds': 60})
        self.assertEqual(set(configure[3]), {'operation', 'minutes', 'seconds'})
        self.assertNotIn('기밀 슬라이드 내용', repr(configure))
        self.assertEqual(command, Command('set_timer', 750, timer_revision=1))

    def test_none_does_not_call_another_tool_or_write_keyboard(self):
        self.client.responses = [{'tool': 'none'}]
        self.assertFalse(self.tools.execute(self.tools._decide(self.media), self.keyboard))
        self.assertEqual(len(self.client.calls), 1)
        self.keyboard.send_command.assert_not_called()

    def test_silent_wav_does_not_call_api_and_clears_prior_trace(self):
        self.client.calls.append(('previous_request',))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'silent.wav'
            with wave.open(str(path), 'wb') as audio:
                audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                audio.writeframes(b'\0\0' * 3200)
            self.assertIsNone(self.tools.decide(path))
            self.assertEqual(self.client.calls, [])

            path.write_bytes(path.read_bytes()[:-2])
            with self.assertRaises(ValueError):
                self.tools.decide(path)
        self.assertEqual(self.client.calls, [])

    def test_invalid_timer_or_slide_result_never_executes(self):
        for tool, result, raises in (
            ('find_slide', {'page': 'none'}, False),
            ('find_slide', {'page': '4'}, True),
            ('configure_timer', {'operation': 'invalid', 'minutes': '0', 'seconds': '0'}, False),
            ('configure_timer', {'operation': 'set_timer', 'minutes': '0', 'seconds': '60'}, True),
            ('configure_timer', {'operation': 'set_timer', 'minutes': '120', 'seconds': '1'}, True),
        ):
            with self.subTest(tool=tool, result=result):
                self.client.responses = [{'tool': tool}, result]
                if raises:
                    with self.assertRaises(ValueError):
                        self.tools._decide(self.media)
                else:
                    self.assertIsNone(self.tools._decide(self.media))
                self.assertEqual(len(self.client.calls), 2)
        self.keyboard.send_command.assert_not_called()
        self.assertEqual(self.timer.snapshot()['state'], 'IDLE')

    def test_next_uses_one_stage_and_stale_page_cancels_keypress(self):
        self.client.responses = [{'tool': 'next_slide'}]
        command = self.tools._decide(self.media)
        self.assertEqual(len(self.client.calls), 1)
        self.presentation.visible_page.return_value = 1
        with self.assertRaises(ValueError):
            self.tools.execute(command, self.keyboard)
        self.keyboard.send_command.assert_not_called()

    def test_stale_timer_revision_cannot_overwrite_current_state(self):
        self.client.responses = [{'tool': 'configure_timer'},
                                 {'operation': 'set_start_timer', 'minutes': '3', 'seconds': '0'}]
        command = self.tools._decide(self.media)
        self.timer.apply('set_timer', 60)
        with self.assertRaises(ValueError):
            self.tools.execute(command, self.keyboard)
        self.assertEqual(self.timer.snapshot()['duration_seconds'], 60)


class MuPDFKeyboardTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / 'keyboard.py'
        spec = importlib.util.spec_from_file_location('mupdf_test_keyboard', path)
        module = importlib.util.module_from_spec(spec)
        self.keys = SimpleNamespace(EV_KEY=1, KEY_F=33, KEY_EQUAL=13,
                                    KEY_LEFTSHIFT=42, KEY_MINUS=12)
        with patch.dict(sys.modules, {'evdev': SimpleNamespace(UInput=Mock(), ecodes=self.keys)}):
            spec.loader.exec_module(module)
        self.keyboard = module.VirtualKeyboard()
        self.keyboard.device = Mock()

    def test_fullscreen_and_zoom_keys_match_mupdf(self):
        key = self.keys
        expected = {
            'FULLSCREEN': [(key.KEY_F, 1), (key.KEY_F, 0)],
            'ZOOM_IN': [(key.KEY_LEFTSHIFT, 1), (key.KEY_EQUAL, 1),
                        (key.KEY_EQUAL, 0), (key.KEY_LEFTSHIFT, 0)],
            'ZOOM_OUT': [(key.KEY_MINUS, 1), (key.KEY_MINUS, 0)],
        }
        for command, events in expected.items():
            with self.subTest(command=command), patch.dict(os.environ, {'VOICE_PDF_WINDOW': ''}):
                self.keyboard.device.reset_mock()
                self.assertTrue(self.keyboard.send_command(command))
                report = []
                for code, state in events:
                    report.extend([call.write(key.EV_KEY, code, state), call.syn()])
                self.assertEqual(self.keyboard.device.mock_calls, report)

    def test_zoom_releases_shift_on_keypress_failure(self):
        self.keyboard.tap = Mock(side_effect=OSError('keypress failed'))
        with patch.dict(os.environ, {'VOICE_PDF_WINDOW': ''}), self.assertRaises(OSError):
            self.keyboard.send_command('ZOOM_IN')
        key = self.keys
        self.assertEqual(self.keyboard.device.mock_calls, [
            call.write(key.EV_KEY, key.KEY_LEFTSHIFT, 1), call.syn(),
            call.write(key.EV_KEY, key.KEY_LEFTSHIFT, 0), call.syn(),
        ])


class DecisionsClientTests(unittest.TestCase):
    def test_none_context_sends_wav_without_a_text_block(self):
        client = DecisionsClient(key='test-key')
        media = {'type': 'audio', 'mime_type': 'audio/wav', 'data': 'audio-data'}
        questions = {'tool': choice('Choose a tool.', {'none': 'none', 'next': 'next page'})}
        with patch('voice_tools.http.client.HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"answers":{"tool":{"choice":"none"}}}'
            client.ask('select_tool', media, None, questions)
            payload = json.loads(conn.request.call_args.args[2])
            self.assertEqual(payload['input'], [media])
            client.ask('select_tool', media, {'task': 'classify'}, questions)
            payload = json.loads(conn.request.call_args.args[2])
            self.assertEqual(payload['input'], [{'type': 'text', 'text': '{"task": "classify"}'}, media])

    def test_reuses_connection_and_rejects_out_of_schema_choice(self):
        client = DecisionsClient(key='test-key')
        media = {'type': 'audio', 'mime_type': 'audio/wav', 'data': 'audio-data'}
        context = {'pdf_active': True, 'timer_state': 'IDLE'}
        questions = {'tool': choice('Choose the requested tool.', {'none': 'none', 'next': 'next page'})}
        with patch('voice_tools.http.client.HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.side_effect = [
                b'{"answers":{"tool":{"choice":"next","confidence":0.9}}}',
                b'{"answers":{"tool":{"choice":"unlisted"}}}',
            ]
            self.assertEqual(client.ask('select_tool', media, context, questions), {'tool': 'next'})
            with self.assertRaises(ValueError):
                client.ask('select_tool', media, context, questions)
            connect.assert_called_once()
            conn.close.assert_called_once()
            self.assertEqual(conn.request.call_count, 2)
            method, path, payload, _ = conn.request.call_args.args
            self.assertEqual((method, path), ('POST', '/v1beta/decisions'))
            self.assertEqual(json.loads(payload), {
                'model': 'gemini-decision-1',
                'input': [{'type': 'text', 'text': json.dumps(context)}, media],
                'questions': questions,
            })
            self.assertEqual(client.calls[0]['confidence'], {'tool': 0.9})

    def test_replays_recorded_router_misroutes_without_execution(self):
        # Frozen first-stage responses from tool-smoke.jsonl. The threshold
        # rejects these tool selections before a second request or execution.
        misroutes = (
            ('page-ko-wav-01', 'start_timer', 0.5064234201627812),
            ('page-ko-wav-05', 'configure_timer', 0.7412466198756881),
            ('timer-13', 'start_timer', 0.6242136979710513),
        )
        for case_id, tool, confidence in misroutes:
            with self.subTest(case=case_id), patch('voice_tools.http.client.HTTPSConnection') as connect:
                timer = PresentationTimer(clock=lambda: 0)
                timer.apply('set_timer', 720)
                presentation = Mock()
                presentation.observe.return_value = (15, [12, 15])
                client = DecisionsClient(key='test-key')
                tools = VoiceTools(presentation, timer, client)
                keyboard = Mock()
                conn = connect.return_value
                response = conn.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps({'answers': {
                    'tool': {'choice': tool, 'confidence': confidence},
                }}).encode()
                with self.assertRaises(DecisionRejected):
                    command = tools._decide({'type': 'audio', 'mime_type': 'audio/wav', 'data': ''})
                    tools.execute(command, keyboard)
                conn.request.assert_called_once()
                keyboard.send_command.assert_not_called()
                self.assertEqual(timer.snapshot()['state'], 'PAUSED')
                self.assertEqual(client.calls[0]['choices'], {'tool': tool})
                self.assertEqual(client.calls[0]['confidence'], {'tool': confidence})

    def test_high_confidence_valid_route_still_executes(self):
        presentation, keyboard = Mock(), Mock()
        presentation.observe.return_value = (15, [12, 15])
        presentation.visible_page.return_value = 15
        keyboard.send_command.return_value = True
        client = DecisionsClient(key='test-key')
        tools = VoiceTools(presentation, PresentationTimer(), client)
        with patch('voice_tools.http.client.HTTPSConnection') as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"answers":{"tool":{"choice":"next_slide","confidence":0.8}}}'
            command = tools._decide({'type': 'audio', 'mime_type': 'audio/wav', 'data': ''})
            self.assertTrue(tools.execute(command, keyboard))
            connect.return_value.request.assert_called_once()
        keyboard.send_command.assert_called_once_with('NEXT')

    def test_missing_and_nonfinite_executable_confidences_are_rejected(self):
        client = DecisionsClient(key='test-key')
        questions = {'tool': choice('Choose the requested tool.', {'none': 'none', 'next': 'next page'})}
        for confidence in (None, '0.9', True, float('nan'), float('inf'), 0.799):
            with self.subTest(confidence=confidence), patch('voice_tools.http.client.HTTPSConnection') as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                answer = {'choice': 'next'}
                if confidence is not None:
                    answer['confidence'] = confidence
                response.read.return_value = json.dumps({'answers': {'tool': answer}}).encode()
                with self.assertRaises(DecisionRejected):
                    client.ask('select_tool', {'type': 'text', 'text': 'test'}, {}, questions)
                client.close()

    def test_low_confidence_page_after_valid_router_choice_is_blocked(self):
        presentation = Mock()
        presentation.observe.return_value = (15, [12, 15])
        presentation.pdf = Path('slides.pdf')
        presentation.slides = {15: 'Current page', 22: 'Results'}
        client = DecisionsClient(key='test-key')
        tools = VoiceTools(presentation, PresentationTimer(), client)
        with patch('voice_tools.http.client.HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.side_effect = [
                b'{"answers":{"tool":{"choice":"find_slide","confidence":0.95}}}',
                b'{"answers":{"page":{"choice":"22","confidence":0.7006758363406895}}}',
            ]
            with self.assertRaises(DecisionRejected):
                tools._decide({'type': 'audio', 'mime_type': 'audio/wav', 'data': ''})
            self.assertEqual(conn.request.call_count, 2)
        self.assertEqual(client.calls[-1]['choices'], {'page': '22'})


class AudioEntryPointTests(unittest.TestCase):
    def test_process_audio_calls_voice_tools_without_stt(self):
        from voice_remote import process_audio

        tools = Mock()
        command = Command('next_slide', page_before=2)
        tools.decide.return_value = command
        tools.execute.return_value = True
        tools.client.calls = [{'stage': 'select_tool', 'ms': 99}]
        stt, keyboard = Mock(), Mock()
        pcm = b'\0\x20\0\xe0' * 1600
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as output:
            raw = Path(directory) / 'capture.pcm'
            raw.write_bytes(pcm)
            process_audio(raw, SimpleNamespace(voice_tools=tools), stt, keyboard, time.monotonic())
            wav_path = raw.with_suffix('.wav')
            with wave.open(str(wav_path), 'rb') as audio:
                self.assertEqual(audio.readframes(audio.getnframes()), pcm)
            tools.decide.assert_called_once_with(wav_path)
        tools.execute.assert_called_once_with(command, keyboard)
        self.assertEqual(stt.mock_calls, [])
        result = json.loads(output.getvalue().removeprefix('ToolResult '))
        self.assertTrue(result['executed'])
        self.assertEqual(result['command']['action'], 'next_slide')
