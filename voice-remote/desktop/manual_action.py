"""Exercise the real PDF executor without speech or a model request."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from keyboard import VirtualKeyboard
from presentation import Presentation, open_presentation
from timer_controller import PresentationTimer
from voice_tools import Command, VoiceTools, PAGE_ACTIONS


parser = argparse.ArgumentParser()
parser.add_argument('--pdf', type=Path, required=True)
parser.add_argument('--window', required=True)
parser.add_argument('--action', choices=sorted(PAGE_ACTIONS), required=True)
parser.add_argument('--value', type=int)
args = parser.parse_args()
os.environ['VOICE_PDF_WINDOW'] = args.window
presentation = open_presentation(args.pdf, Presentation)
try:
    service = VoiceTools(presentation, PresentationTimer(), client=object())
    with VirtualKeyboard() as keyboard:
        result = service.execute(Command(args.action, args.value, page_before=presentation.visible_page()), keyboard)
    if not result:
        raise SystemExit('PDF 창을 선택하지 못했습니다.')
finally:
    presentation.close()
