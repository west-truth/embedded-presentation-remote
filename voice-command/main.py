"""Raspberry Pi 발표 리모컨의 실행 진입점."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import signal
import sys
import threading
import time
import webbrowser

from modules.config import load_settings, update_settings
from pipeline import VoiceCommandController
from server import create_server


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Voice Command 발표 리모컨")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 끄기")
    parser.add_argument("--auto-start", action="store_true", help="서버와 함께 리모컨 시작")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--headless", action="store_true", help="웹 UI 없이 리모컨 실행")
    mode.add_argument("--test-text", metavar="명령", help="텍스트 명령을 실행하고 JSON 출력")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        settings = load_settings()
        if args.pdf is not None:
            settings = update_settings(settings, {"pdf_path": str(args.pdf.resolve())})
    except (OSError, ValueError) as error:
        print(f"환경 설정을 읽을 수 없습니다. {error}", file=sys.stderr)
        return 1

    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    def should_stop():
        return stopping

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, request_stop)

    controller = VoiceCommandController(settings)
    try:
        if args.test_text is not None:
            if settings.pdf_path:
                controller.open_pdf(settings.pdf_path)
            outcome = controller.run_text_command(args.test_text)
            state = controller.snapshot()
            print(json.dumps({"outcome": asdict(outcome), "decision": state["last_decision"],
                              "tool": state["last_tool"]}, ensure_ascii=False))
            return 0 if outcome.ok else 1
        if args.headless:
            controller.subscribe(lambda event: print(json.dumps(event, ensure_ascii=False), flush=True))
            controller.start()
            while not stopping:
                time.sleep(.2)
            return 0

        if args.auto_start:
            controller.start()
        else:
            controller.check_drivers()
            if settings.pdf_path:
                controller.open_pdf(settings.pdf_path)
        return run_web(controller, args, should_stop)
    except (OSError, ValueError) as error:
        print(f"Voice Command 실행 오류 · {error}", file=sys.stderr)
        return 1
    finally:
        controller.stop()


def run_web(controller, args, should_stop):
    server = create_server(controller, args.host, args.port)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, name="web-server")
    worker.start()
    display_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    url = f"http://{display_host}:{server.server_port}"
    try:
        print(f"Voice Command · {url}", flush=True)
        if not args.no_browser and not should_stop():
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True, name="open-browser").start()
        while worker.is_alive() and not should_stop():
            time.sleep(.2)
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
