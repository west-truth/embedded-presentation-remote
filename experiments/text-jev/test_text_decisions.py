import base64
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'voice-remote'))
from text_candidates import extract_candidates
from text_decisions import TextVoiceTools, build_request
from timer_controller import PresentationTimer


class TextTests(unittest.TestCase):
    def test_useful_number_forms(self):
        for text, field, expected in [
            ('열2번째 슬라이드를 외워줄 수 있나요', 'page', [12]),
            ('이 분 으로 맞 추고 바로 시작 해', 'duration', [120]),
            ('1분5초로 해 줘', 'duration', [65]),
            ('한 시간 반 맞춰 줘', 'duration', [5400]),
            ('스무 한 분 으로 타이머 설 정해 줘', 'duration', [1260]),
            ('12 페이 지로 이동 해 줘', 'page', [12]),
            ('13페야.', 'page', [13]),
            ('13페이요.', 'page', [13]),
            ('제3페 들어 갈게요.', 'page', [3]),
            ('5십3 페이지요.', 'page', [53]),
            ('마이너스 2 분 타이머 맞춰 줘', 'duration', [-120]),
            ('십이 분, 아니 십오 분', 'duration', [720, 900]),
            ('12쪽 말고 999쪽', 'page', [12, 999]),
            ('이쪽으로 가 줘', 'page', []),
        ]:
            with self.subTest(text=text):
                self.assertEqual([c['value'] for c in extract_candidates(text)[field].values()], expected)

    def test_small_context(self):
        state, questions = build_request('다음 장 보여줘', 5000, 15)
        self.assertEqual(set(questions), {'action'})
        self.assertEqual(set(state), {'request', 'presentation', 'candidates'})

    def test_timer_and_page_executor(self):
        client = SimpleNamespace(calls=[], ask=lambda state, questions: {
            'action': {'choice': 'set_start_timer', 'confidence': .5}, 'duration': {'choice': 't0'}})
        presentation = SimpleNamespace(slides=dict.fromkeys(range(1, 31)), observe=lambda: (15, []), visible_page=lambda: 15)
        timer = PresentationTimer(clock=lambda: 0)
        service = TextVoiceTools(presentation, timer, client=client)
        cmd = service.decide_text('2분 맞추고 바로 시작')
        self.assertEqual((cmd.action, cmd.value), ('set_start_timer', 120))
        service.execute(cmd, None)
        self.assertEqual(timer.snapshot()['state'], 'RUNNING')
        client.ask = lambda state, questions: {'action': {'choice': 'go_to_page'}, 'page': {'choice': 'p0'}}
        keys = []
        service.execute(service.decide_text('열2번째 보여 줘'), SimpleNamespace(send_command=lambda key: keys.append(key)))
        self.assertEqual(keys, [12])

    def test_only_content_search_sends_wav_and_catalog_to_second_model(self):
        slides = {page: '측정 결과와 장치 구성' for page in range(1, 21)}
        slides[8] = 'USB 마이크 클리핑 그래프\n마이크 이득에 따른 입력 변화'
        jev = Mock(calls=[])
        flash = Mock(calls=[])
        flash.choose_slide.return_value = 8
        presentation = SimpleNamespace(slides=slides, observe=lambda: (1, []))
        recognizer = SimpleNamespace(recognize=lambda path: '마 이 크 클 리 핑 나온 쪽 보여 줘')
        service = TextVoiceTools(presentation, PresentationTimer(), recognizer, jev, flash)

        jev.ask.return_value = {'action': {'choice': 'next_slide'}}
        self.assertEqual(service.decide_text('다음 장').action, 'next_slide')
        flash.choose_slide.assert_not_called()

        jev.ask.return_value = {'action': {'choice': 'find_slide_by_content'}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'command.wav'
            with wave.open(str(path), 'wb') as wav:
                wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\x00\x04' * 4000)
            command = service.decide(path)
            audio, candidates = flash.choose_slide.call_args.args
            self.assertEqual(base64.b64decode(audio['data']), path.read_bytes())
        self.assertEqual((command.action, command.value), ('go_to_page', 8))
        self.assertIn(8, candidates)
        self.assertEqual(set(candidates), set(slides))
        self.assertNotIn('slides', jev.ask.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
