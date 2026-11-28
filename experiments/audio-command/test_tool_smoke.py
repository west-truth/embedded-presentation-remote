"""Offline contract checks for the STT Decisions smoke runner."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import tool_smoke


class ToolSmokeSTTTests(unittest.TestCase):
    def test_raw_recognition_reaches_both_stages_and_blank_skips_network(self):
        transcript = ' 실제 STT 출력: 30쪽? '
        now = 0.0
        requests, waits, loaded, recognized = [], [], [], []

        class Recognizer:
            def __init__(self, model_dir, threads, language):
                nonlocal now
                loaded.append((threads, language))
                now += 0.2

            def recognize(self, wav):
                nonlocal now
                now += 0.025
                recognized.append(wav.name)
                return transcript if len(recognized) == 1 else ''

        class Connection:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, method, url, data, headers):
                nonlocal now
                payload = json.loads(data)
                requests.append(payload)
                field, answer = ('tool', 'find_slide') if len(requests) == 1 else ('page', '12')
                self.response = json.dumps({'answers': {field: {'choice': answer, 'confidence': 0.99}}}).encode()
                now += 0.035

            def getresponse(self):
                return SimpleNamespace(status=200, read=lambda: self.response)

            def close(self):
                pass

        def sleep(seconds):
            nonlocal now
            waits.append(seconds)
            now += seconds

        voice_root = tool_smoke.HERE.parent.parent / 'voice-remote'
        with TemporaryDirectory() as directory, patch.object(sys, 'path', [str(voice_root), *sys.path]):
            model_dir = Path(directory)
            (model_dir / 'model.int8.onnx').touch()
            output = model_dir / 'results.jsonl'
            argv = ['tool_smoke.py', '--output', str(output), '--phase', 'full', '--input-mode', 'stt',
                    '--model-dir', str(model_dir), '--ids', 'page-ko-wav-05', 'page-ko-wav-08']
            with (patch.object(sys, 'argv', argv), patch('audio.SpeechRecognizer', Recognizer),
                  patch('http.client.HTTPSConnection', Connection), patch('time.perf_counter', lambda: now),
                  patch('time.sleep', sleep), patch.dict(os.environ, {'GEMINI_API_KEY': 'mock-only'})):
                tool_smoke.main()
            recognized_row, empty_row = [json.loads(line) for line in output.read_text(encoding='utf-8').splitlines()]

        self.assertEqual(loaded, [(4, 'ko')])
        self.assertEqual(len(requests), 2)
        for request in requests:
            self.assertEqual([part['type'] for part in request['input']], ['text', 'text'])
            self.assertEqual(request['input'][-1], {'type': 'text', 'text': transcript})
        self.assertEqual(set(json.loads(requests[1]['input'][0]['text'])), {'document', 'current_page', 'recent_pages'})
        self.assertEqual(recognized_row['transcript'], transcript)
        self.assertEqual(empty_row['transcript'], '')
        self.assertEqual(empty_row['stages'], [])
        self.assertEqual(len(waits), 1)
        self.assertGreater(waits[0], 14)
        for row, decision_ms, total_ms in ((recognized_row, 70, 95), (empty_row, 0, 25)):
            self.assertTrue(row['exact'])
            self.assertEqual(row['model_load_ms'], 200)
            self.assertEqual(row['stt_ms'], 25)
            self.assertEqual(row['decision_ms'], decision_ms)
            self.assertEqual(row['total_ms'], total_ms)
