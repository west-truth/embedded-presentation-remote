"""Pi 바탕화면과 터미널에서 쓰는 실행 옵션 및 단독 테스트."""
import argparse
from dataclasses import asdict
import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from audio import SpeechRecognizer
from decision_client import get_command
from digits import DigitRecognizer
from live_speech import LiveEnglishRecognizer

MODEL_DIR = Path(__file__).resolve().parents[1] / "model"


def main(run_remote):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        launch(run_remote)
    except KeyboardInterrupt:
        pass


def launch(run_remote):
    parser = argparse.ArgumentParser(description="버튼을 누르고 말하는 PDF 리모컨")
    parser.add_argument("--pages", type=int)
    parser.add_argument("--language", choices=("en", "ko"), default="ko")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--digits", action="store_true")
    modes.add_argument("--slide-commands", action="store_true", help="영어 숫자, next, previous")
    modes.add_argument("--local", action="store_true", help="Pi에서 한국어 명령과 발표 제목 찾기")
    modes.add_argument("--natural", choices=("kev", "gemma", "gemini", "gemini-text", "flash-lite", "jev",
                                           "jev-tools", "gemini-decisions-tools"),
                       nargs="?", const="gemini",
                       help="gemini: 원음 Decisions, flash-lite: 원음 Flash-Lite, jev-tools: STT+Jev, "
                            "gemini-decisions-tools: STT+Gemini Decisions")
    parser.add_argument("--pdf", type=Path, help="MuPDF에서 사용할 발표 자료")
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--threads", type=int)
    parser.add_argument("--alsa-device", default="plughw:CARD=Device,DEV=0")
    parser.add_argument("--decision-min-confidence", type=float, default=0.8,
                        help="Gemini 원음 Decisions 모드의 실행 신뢰도 기준 (기본 0.8)")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--parse")
    checks.add_argument("--send-page", type=int)
    checks.add_argument("--recognize-wav", type=Path)
    if len(sys.argv) == 1:
        args = parser.parse_args(["--natural", "gemini"] if
                                 (os.environ.get("GEMINI_API_KEY") or (Path.home() / ".config/voice-remote/gemini.key").is_file())
                                 else ["--pages", "30", "--language", "en", "--digits"])
    else:
        args = parser.parse_args()
    if args.stream and args.natural in ("gemini", "flash-lite"):
        parser.error("Gemini 원음 모드는 --stream을 사용하지 않습니다.")
    if not 0 <= args.decision_min_confidence <= 1:
        parser.error("--decision-min-confidence는 0~1이어야 합니다.")
    args.voice_tools = None
    text_tools = args.natural in ("jev-tools", "gemini-decisions-tools")
    if text_tools and (args.language != "ko" or args.stream):
        parser.error(f"{args.natural}는 한국어 버튼 녹음 모드입니다.")
    if args.local or text_tools or args.natural in ("gemini", "gemini-text", "flash-lite"):
        if args.local and args.language != "ko":
            parser.error("로컬 명령은 --language ko를 사용하세요.")
        try:
            if args.local:
                from local_commands import LocalPresentation
                from presentation import open_presentation
                args.presentation = open_presentation(args.pdf, LocalPresentation)
            elif args.natural == "gemini-text":
                from gemini import open_presentation
                args.presentation = open_presentation(args.pdf)
            else:
                from presentation import Presentation, open_presentation
                from timer_bridge import runtime_timer
                from voice_tools import DecisionsClient, VoiceTools
                presentation_type = Presentation
                if text_tools:
                    from slide_search import SearchablePresentation
                    presentation_type = SearchablePresentation
                args.presentation = open_presentation(args.pdf, presentation_type)
                if text_tools:
                    from text_decisions import GeminiTextClient, TextVoiceTools
                    client = GeminiTextClient() if args.natural == "gemini-decisions-tools" else None
                    args.voice_tools = TextVoiceTools(args.presentation, runtime_timer(), client=client)
                elif args.natural == "flash-lite":
                    from flash_audio import FlashVoiceTools
                    args.voice_tools = FlashVoiceTools(args.presentation, runtime_timer())
                else:
                    args.voice_tools = VoiceTools(args.presentation, runtime_timer(),
                                                  DecisionsClient(min_confidence=args.decision_min_confidence))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            parser.error(f"발표 PDF를 읽을 수 없습니다: {error}")
        args.pages = len(args.presentation.slides)
    if args.pages is None and args.recognize_wav is None:
        parser.error("--pages is required")
    if args.pages is not None and not 1 <= args.pages <= 9999:
        parser.error("PDF page count must be 1 to 9999")
    if args.threads is None:
        args.threads = 4 if args.local or args.natural else 2
    if args.threads < 1:
        parser.error("--threads must be positive")
    if args.digits and args.language != "en":
        parser.error("Use --language en with --digits")
    if args.slide_commands and args.language != "en":
        parser.error("Use --language en with --slide-commands")
    if args.stream and (not args.natural or args.language != "en"):
        parser.error("Use --language en --natural MODEL with --stream")
    if args.voice_tools is not None:
        try:
            if text_tools and args.parse is None and args.send_page is None:
                args.voice_tools.recognizer = SpeechRecognizer(args.model_dir, args.threads, language="ko", use_itn=True)
            if args.parse is not None or args.recognize_wav is not None:
                command = (args.voice_tools.decide_text(args.parse) if args.parse is not None
                           else args.voice_tools.decide(args.recognize_wav))
                print(json.dumps({"command": asdict(command) if command else None,
                                  "calls": args.voice_tools.client.calls}, ensure_ascii=False))
                return
            if args.send_page is None:
                run_remote(args, None)
                return
        finally:
            args.voice_tools.close()
            args.presentation.close()
    if args.parse is not None:
        result = get_command(args.parse, args)
        print(result if result is not None else "No valid page command")
        return
    if args.send_page is not None:
        from keyboard import VirtualKeyboard
        if not 1 <= args.send_page <= args.pages:
            parser.error("Page outside PDF range")
        with VirtualKeyboard() as keyboard:
            keyboard.send_page(args.send_page)
            time.sleep(0.1)
        return
    if args.digits or args.slide_commands:
        model = DigitRecognizer(args.model_dir, args.language, slide_commands=args.slide_commands)
    elif args.stream:
        model = LiveEnglishRecognizer(args.model_dir)
    else:
        model = SpeechRecognizer(args.model_dir, args.threads, args.pages, args.language)
    if args.recognize_wav is not None:
        text = model.recognize(args.recognize_wav)
        logging.info("STT result=%r", text)
        if args.pages is not None:
            logging.info("Decision=%s", get_command(text, args))
        return
    run_remote(args, model)
