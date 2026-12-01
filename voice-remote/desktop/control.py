import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk


DESKTOP = Path(__file__).resolve().parent
PROJECT = DESKTOP.parent
sys.path.insert(0, str(PROJECT))
import mygpio as GPIO
from api_keys import API_KEY_ENV, key_path, load_saved_key, save_key
from status_indicator import TimerLedController
from timer_controller import PresentationTimer
from timer_bridge import TimerBridge
from timer_overlay import TIMER_EVENT_LABELS, TimerOverlay
TEST_PDF = DESKTOP / "test-slides.pdf"
TEST_TITLE = f"{TEST_PDF.name} - "
VOICE_OPTIONS = {
    "local-en": ("시연 · 영어 번호 / next / previous", "en", "one two", ["--slide-commands"]),
    "local-ko": ("한국어 · 제목과 별칭", "ko", "다음 장", ["--local"]),
    "digits-en": ("영어 숫자만", "en", "one two", ["--digits"]),
    "gemini-ko": ("Gemini · 한국어 음성 도구", "ko", "다음 장 보여 줘", ["--natural", "gemini"]),
    "jev-tools-ko": ("Jev · 한국어 발표 도구", "ko", "2분 맞추고 바로 시작해", ["--natural", "jev-tools"]),
    "gemini-decisions-tools-ko": ("Gemini Decisions · 한국어 발표 도구", "ko", "2분 맞추고 바로 시작해",
                                  ["--natural", "gemini-decisions-tools"]),
    "gemini-flash-lite-ko": ("Gemini 3.5 Flash-Lite · 원음", "ko", "2분 맞추고 바로 시작해", ["--natural", "flash-lite"]),
    "gemini-en": ("Gemini · 영어 음성 도구", "en", "Show the next slide", ["--natural", "gemini"]),
    "ko": ("한국어 문장", "ko", "열두 쪽으로", []),
    "en": ("영어 문장", "en", "Go to page twelve", []),
}


def command(*args, timeout=10, check=True):
    result = subprocess.run(args, cwd=PROJECT, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{args[0]} 실행 실패")
    return result.stdout.strip()


def wait_for(observe, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = observe()
        if result:
            return result
        time.sleep(0.15)
    raise RuntimeError(message)


def page_info(window, pdf=TEST_PDF):
    title = command("xdotool", "getwindowname", window, check=False)
    match = re.fullmatch(re.escape(pdf.name) + r" - (\d+)/(\d+)", title)
    return (int(match[1]), int(match[2])) if match else (None, None)


def confirm_move(window, before, action, pdf):
    _, total = page_info(window, pdf)
    if total is None:
        return "PDF 쪽수 확인 실패"
    if action.isdecimal():
        target = int(action)
    elif before is not None:
        target = min(total, before + 1) if action == "NEXT" else max(1, before - 1)
    else:
        return "PDF 쪽수 확인 실패"
    try:
        wait_for(lambda: page_info(window, pdf)[0] == target, 1, "PDF 쪽수 확인 실패")
        return f"MuPDF 화면 확인: {target}/{total}쪽"
    except RuntimeError:
        return f"요청한 {target}쪽을 확인하지 못했습니다. 현재 화면: {page_info(window, pdf)[0]}"


class TestWindow(Gtk.ApplicationWindow):
    def __init__(self, application, local_only=False):
        super().__init__(application=application, title="Voice Remote Local" if local_only else "Voice Remote")
        self.local_only = local_only
        self.set_default_size(620, 900)
        self.move(32, 104)
        self.screen_width = self.get_screen().get_width()
        self.busy = False
        self.voice_on = False
        self.stop_requested = threading.Event()
        self.voice = None
        self.voice_thread = None
        self.viewer = None
        self.closed = False
        self.log_path = Path.home() / '.cache/voice-remote/test-session.log'
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.pdf_window = None
        self.viewer_pdf = None
        self.timer = PresentationTimer()
        self.timer_overlay = TimerOverlay()
        self.timer_bridge = TimerBridge(self.timer, self.queue_timer_notice)
        timer_pin = int(os.environ.get("VOICE_TIMER_LED_PIN", "23"))
        self.timer_led = TimerLedController(GPIO, pin=timer_pin if timer_pin != 18 else 0)

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=14)
        self.add(panel)
        heading = Gtk.Label(label="발표 리모컨 기능 테스트", xalign=0)
        heading.get_style_context().add_class("heading")
        panel.pack_start(heading, False, False, 0)

        language_row = Gtk.Box(spacing=10)
        language_row.pack_start(Gtk.Label(label="음성 인식", xalign=0), False, False, 0)
        self.language = Gtk.ComboBoxText()
        for option, (label, _, _, _) in VOICE_OPTIONS.items():
            if option.startswith("local-") == local_only:
                self.language.append(option, label)
        initial_mode = "local-en" if local_only else os.environ.get("VOICE_REMOTE_MODE", "gemini-ko")
        if not self.language.set_active_id(initial_mode):
            self.language.set_active_id("gemini-ko")
        language_row.pack_start(self.language, False, False, 0)
        if not local_only:
            api_settings = Gtk.Button(label="API 키 설정")
            api_settings.connect("clicked", self.edit_api_keys)
            language_row.pack_end(api_settings, False, False, 0)
        panel.pack_start(language_row, False, False, 0)
        pdf_row = Gtk.Box(spacing=10)
        pdf_row.pack_start(Gtk.Label(label="발표 PDF", xalign=0), False, False, 0)
        self.pdf = Gtk.FileChooserButton(title="발표 PDF 선택", action=Gtk.FileChooserAction.OPEN)
        only_pdf = Gtk.FileFilter()
        only_pdf.set_name("PDF")
        only_pdf.add_mime_type("application/pdf")
        self.pdf.add_filter(only_pdf)
        lecture = Path.home() / "Documents/W10_Device_Driver.pdf"
        self.pdf.set_filename(str(lecture if lecture.is_file() else TEST_PDF))
        pdf_row.pack_start(self.pdf, True, True, 0)
        panel.pack_start(pdf_row, False, False, 0)
        self.language.connect("changed", lambda *_: self.update_buttons())

        buttons = Gtk.Box(spacing=8, homogeneous=True)
        panel.pack_start(buttons, False, False, 0)
        self.led_button = Gtk.Button(label="LED 2초 켜기")
        self.page_button = Gtk.Button(label="12쪽 이동 테스트")
        self.voice_button = Gtk.Button(label="음성 테스트 시작")
        for button in (self.led_button, self.page_button, self.voice_button):
            buttons.pack_start(button, True, True, 0)
        self.voice_button.get_style_context().add_class("suggested-action")
        self.led_button.connect("clicked", lambda _: self.start_test(self.test_led, "LED 확인 중"))
        self.page_button.connect("clicked", lambda _: self.start_test(self.test_page, "12쪽 이동 확인 중"))
        self.voice_button.connect("clicked", self.toggle_voice)

        self.mic_button = Gtk.Button(label="마이크 보정 · 안내에 따라 5초 말하기")
        self.mic_button.connect("clicked", lambda _: self.start_test(self.test_mic, "마이크 보정을 시작합니다. 안내가 나오면 평소 목소리로 말해주세요."))
        panel.pack_start(self.mic_button, False, False, 0)

        page_frame = Gtk.Frame(label="페이지 직접 조작 · 음성 인식 없이 실행")
        page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=8)
        page_frame.add(page_box)
        self.page_controls = []
        row = Gtk.Box(spacing=5, homogeneous=True)
        for label, action in (("처음", "first_slide"), ("이전", "previous_slide"),
                              ("다음", "next_slide"), ("마지막", "last_slide")):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, a=action: self.manual_page_clicked(a))
            row.pack_start(button, True, True, 0)
            self.page_controls.append(button)
        page_box.pack_start(row, False, False, 0)
        row = Gtk.Box(spacing=5)
        self.page_number = Gtk.SpinButton.new_with_range(1, 9999, 1)
        self.page_number.set_value(12)
        row.pack_start(self.page_number, False, False, 0)
        for label, action in (("쪽 이동", "go_to_page"), ("전체화면", "fullscreen"),
                              ("확대 +", "zoom_in"), ("축소 −", "zoom_out")):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, a=action: self.manual_page_clicked(a))
            row.pack_start(button, True, True, 0)
            self.page_controls.append(button)
        page_box.pack_start(row, False, False, 0)
        panel.pack_start(page_frame, False, False, 0)

        timer_frame = Gtk.Frame(label="타이머 · 화면 버튼과 음성이 같은 타이머를 조작")
        timer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=8)
        timer_frame.add(timer_box)
        row = Gtk.Box(spacing=5)
        self.timer_minutes = Gtk.SpinButton.new_with_range(0, 120, 1)
        self.timer_seconds = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.timer_seconds.set_value(30)
        for widget in (self.timer_minutes, Gtk.Label(label="분"), self.timer_seconds, Gtk.Label(label="초")):
            row.pack_start(widget, False, False, 0)
        for label, action in (("설정만", "set_timer"), ("설정 후 시작", "set_start_timer")):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, a=action: self.manual_timer(a))
            row.pack_start(button, True, True, 0)
        timer_box.pack_start(row, False, False, 0)
        row = Gtk.Box(spacing=5, homogeneous=True)
        for label, action in (("시작 / 재개", "start_timer"), ("일시정지", "pause_timer"),
                              ("남은 시간", "timer_status"), ("초기화", "reset_timer")):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, a=action: self.manual_timer(a))
            row.pack_start(button, True, True, 0)
        timer_box.pack_start(row, False, False, 0)
        self.timer_label = Gtk.Label(label="타이머 미설정", xalign=0, wrap=True)
        timer_box.pack_start(self.timer_label, False, False, 0)
        panel.pack_start(timer_frame, False, False, 0)

        self.status = Gtk.Label(label="테스트 버튼을 선택하세요.", xalign=0, wrap=True)
        self.status.get_style_context().add_class("status")
        panel.pack_start(self.status, False, False, 0)
        panel.pack_start(Gtk.Label(label="실행 로그", xalign=0), False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        panel.pack_start(scroller, True, True, 0)
        self.log = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.log.set_left_margin(10)
        self.log.set_right_margin(10)
        self.log.set_top_margin(8)
        scroller.add(self.log)
        self.connect("destroy", self.on_close)
        self.timer_tick = GLib.timeout_add(200, self.refresh_timer)

    def edit_api_keys(self, _button):
        try:
            saved = {provider: load_saved_key(provider) for provider in API_KEY_ENV}
        except (OSError, UnicodeError):
            self.report(None, "저장된 API 키를 읽지 못했습니다. 파일 권한과 형식을 확인하세요.")
            return

        dialog = Gtk.Dialog(title="API 키 설정", transient_for=self, modal=True)
        dialog.add_button("닫기", Gtk.ResponseType.CANCEL)
        dialog.add_button("저장", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        grid = Gtk.Grid(row_spacing=8, column_spacing=12, margin=14)
        dialog.get_content_area().add(grid)
        entries = {}
        for row, (provider, label) in enumerate((("gemini", "Gemini"), ("openrouter", "OpenRouter · Jev"))):
            entry = Gtk.Entry(visibility=False, activates_default=True, width_chars=32)
            entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            entry.set_text(saved[provider])
            grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
            grid.attach(entry, 1, row, 1, 1)
            entries[provider] = entry
        status = Gtk.Label(label="빈칸으로 저장하면 Pi에 저장된 해당 키를 지웁니다.", xalign=0, wrap=True)
        grid.attach(status, 0, len(entries), 2, 1)
        dialog.show_all()
        try:
            while dialog.run() == Gtk.ResponseType.OK:
                keys = {provider: entry.get_text().strip() for provider, entry in entries.items()}
                if any(value and (not value.isascii() or not value.isprintable() or " " in value)
                       for value in keys.values()):
                    status.set_text("공백 없이 API 키만 붙여 넣으세요.")
                    continue
                try:
                    for provider, value in keys.items():
                        if saved[provider] != value:
                            save_key(provider, value)
                            saved[provider] = value
                except OSError:
                    status.set_text("API 키를 저장하지 못했습니다. 파일 권한을 확인하세요.")
                    continue
                self.report(None, "API 키 설정을 저장했습니다. 다음 음성 테스트부터 적용됩니다.")
                break
        finally:
            dialog.destroy()

    def update_buttons(self):
        for button in self.page_controls:
            button.set_sensitive(not self.busy)
        self.mic_button.set_sensitive(not self.busy and not self.voice_on)
        self.led_button.set_sensitive(not self.busy and not self.voice_on)
        self.page_button.set_sensitive(not self.busy and not self.voice_on)
        self.voice_button.set_sensitive(not self.busy)
        self.language.set_sensitive(not self.busy and not self.voice_on)
        self.pdf.set_sensitive((self.local_only or self.language.get_active_id().startswith("gemini-")
                                or self.language.get_active_id() == "jev-tools-ko")
                               and not self.busy and not self.voice_on)
        self.voice_button.set_label("음성 테스트 종료" if self.voice_on else "음성 테스트 시작")

    def report(self, message, status=None):
        if self.closed:
            return
        if status:
            self.status.set_text(status)
        if message:
            entry = f"[{time.strftime('%H:%M:%S')}] {message.rstrip()}\n"
            with self.log_path.open('a', encoding='utf-8') as saved_log:
                saved_log.write(entry)
            buffer = self.log.get_buffer()
            buffer.insert(buffer.get_end_iter(), entry)
            mark = buffer.create_mark(None, buffer.get_end_iter(), False)
            self.log.scroll_to_mark(mark, 0, False, 0, 0)
            buffer.delete_mark(mark)

    def show_timer(self, state):
        if self.closed:
            return
        labels = {"IDLE": "미설정", "PAUSED": "설정 대기" if state['elapsed_seconds'] == 0 else "일시정지",
                  "RUNNING": "진행 중", "FINISHED": "종료"}
        minutes, seconds = divmod(state["remaining_seconds"], 60)
        elapsed_m, elapsed_s = divmod(state["elapsed_seconds"], 60)
        self.timer_led.sync(state)
        led_info = self.timer_led.format_status(self.timer_led.read_status()) if self.timer_led.available else ""
        self.timer_label.set_text(f"발표 타이머 · {labels[state['state']]} · 남음 {minutes:02}:{seconds:02}"
                                 f" / 경과 {elapsed_m:02}:{elapsed_s:02}" + (f" · {led_info}" if led_info else ""))

    def refresh_timer(self):
        if self.closed:
            return False
        events = self.timer.poll_events()
        state = self.timer.snapshot()
        self.show_timer(state)
        for event in events:
            label = TIMER_EVENT_LABELS.get(event, event)
            self.report(f"타이머: {label}")
            self.timer_overlay.show(event, state)
        return True

    def queue_timer_notice(self, action, state):
        GLib.idle_add(self.show_timer_notice, action, state)

    def show_timer_notice(self, action, state):
        if not self.closed:
            # A queued bridge notice can arrive after a newer manual action.
            self.show_timer(self.timer.snapshot())
            self.timer_overlay.show(action, state)

    def manual_timer(self, action):
        value = (self.timer_minutes.get_value_as_int()*60 + self.timer_seconds.get_value_as_int()
                 if action in ('set_timer', 'set_start_timer') else None)
        try:
            state = self.timer.apply(action, value)
            self.show_timer_notice(action, state)
            labels = {'set_timer': '설정만 · 시작 안 함', 'set_start_timer': '설정 후 시작',
                      'start_timer': '시작 / 재개', 'pause_timer': '일시정지',
                      'reset_timer': '초기화', 'timer_status': '남은 시간 조회'}
            self.report(f"직접 조작: {labels[action]} · 남음 {state['remaining_seconds']}초")
        except ValueError as error:
            self.report(str(error), str(error))

    def manual_page_clicked(self, action):
        value = self.page_number.get_value_as_int() if action == 'go_to_page' else None
        pdf = Path(self.pdf.get_filename() or TEST_PDF)
        self.start_test(lambda: self.test_manual_page(action, value, pdf), "PDF 직접 조작 중")

    def test_manual_page(self, action, value, pdf):
        if self.viewer is None or self.viewer.poll() is not None or self.viewer_pdf != pdf:
            window = self.open_demo(pdf)
        else:
            window = self.pdf_window
            title = command('xdotool', 'getwindowname', window)
            command('wlrctl', 'toplevel', 'focus', f'title:{title}')
            wait_for(lambda: command('xdotool', 'getwindowfocus') == window, 3, 'PDF 창 선택 실패')
        before, _ = page_info(window, pdf)
        args = [str(PROJECT / '.venv/bin/python'), str(DESKTOP / 'manual_action.py'),
                '--pdf', str(pdf), '--window', window, '--action', action]
        if value is not None:
            args += ['--value', str(value)]
        command(*args)
        target = {'first_slide': '1', 'last_slide': str(page_info(window, pdf)[1]),
                  'next_slide': 'NEXT', 'previous_slide': 'PREVIOUS', 'go_to_page': str(value)}.get(action)
        return confirm_move(window, before, target, pdf) if target else 'PDF 화면 조작 완료'

    def start_test(self, test, status):
        self.busy = True
        self.update_buttons()
        self.report(status, status)
        threading.Thread(target=self.run_test, args=(test,), daemon=True).start()

    def run_test(self, test):
        try:
            summary = test()
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            summary = f"테스트 실패: {error}"
        GLib.idle_add(self.finish_test, summary)

    def finish_test(self, summary):
        if self.closed:
            return
        self.busy = False
        self.update_buttons()
        self.report(summary, summary)

    def test_led(self):
        return command("bash", str(DESKTOP / "run-tests.sh"), "led")

    def test_mic(self):
        last = "마이크 보정 완료"
        with subprocess.Popen(
            ["bash", str(DESKTOP / "run-tests.sh"), "mic"], cwd=PROJECT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", bufsize=1,
        ) as process:
            for line in process.stdout:
                last = line.strip()
                if last:
                    GLib.idle_add(self.report, last, last)
            if process.wait():
                raise RuntimeError(last)
        return last

    def open_demo(self, pdf=TEST_PDF):
        if self.viewer and self.viewer.poll() is None:
            self.viewer.terminate()
            self.viewer.wait(timeout=3)
        window_search = ("xdotool", "search", "--onlyvisible", "--name", "^" + re.escape(pdf.name) + " - ")
        previous = set(command(*window_search, check=False).split())
        self.viewer = subprocess.Popen(
            ["mupdf-gl", "-r", "64", str(pdf), "1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def new_viewer():
            if self.viewer.poll() is not None:
                raise RuntimeError("MuPDF가 테스트 PDF를 열지 못했습니다.")
            for window in command(*window_search, check=False).split():
                if window not in previous:
                    return window
            return None

        window = wait_for(new_viewer, 8, "MuPDF 창이 열리지 않았습니다.")
        if self.screen_width >= 1440:
            x = 680
            command("xdotool", "windowmove", window, str(x), "125", check=False)
        title = command("xdotool", "getwindowname", window)
        if page_info(window, pdf)[0] != 1:
            raise RuntimeError(f"테스트 PDF가 1쪽에서 열리지 않았습니다. ({title})")
        command("wlrctl", "toplevel", "focus", f"title:{title}", timeout=3)
        wait_for(lambda: command("xdotool", "getwindowfocus", check=False) == window,
                 4, "PDF 창에 초점을 둘 수 없습니다. 다른 메뉴를 닫고 다시 눌러 주세요.")
        self.pdf_window, self.viewer_pdf = window, pdf
        return window

    def test_page(self):
        window = self.open_demo()
        GLib.idle_add(self.report, "MuPDF 1쪽 확인. 가상 키보드로 1, 2, g를 보냅니다.")
        command("bash", str(DESKTOP / "run-tests.sh"), "page")
        wait_for(lambda: command("xdotool", "getwindowname", window, check=False) == f"{TEST_TITLE}12/30",
                 4, "가상 키를 보냈지만 MuPDF에서 12쪽이 확인되지 않았습니다.")
        return "통과: MuPDF가 1쪽에서 12쪽으로 이동했습니다."

    def toggle_voice(self, _button):
        if self.voice_on:
            self.stop_voice()
            self.report("음성 테스트 종료 요청", "음성 테스트를 정리하는 중")
            return
        self.voice_on = True
        self.stop_requested.clear()
        self.update_buttons()
        option = self.language.get_active_id()
        self.report(f"{VOICE_OPTIONS[option][0]} 테스트를 시작합니다.", "PDF와 음성 모델을 여는 중")
        pdf = Path(self.pdf.get_filename() or TEST_PDF) if self.local_only or option.startswith("gemini-") or option == "jev-tools-ko" else TEST_PDF
        self.voice_thread = threading.Thread(target=self.run_voice, args=(option, pdf))
        self.voice_thread.start()

    def run_voice(self, option, pdf):
        summary = "음성 테스트를 종료했습니다."
        _, language, example, flags = VOICE_OPTIONS[option]
        try:
            window = self.open_demo(pdf)
            child_env = {**os.environ, "VOICE_PDF_WINDOW": window, "PYTHONIOENCODING": "utf-8",
                         "VOICE_TIMER_SOCKET": self.timer_bridge.path}
            for provider, env_name in API_KEY_ENV.items():
                if key_path(provider).is_file():
                    child_env.pop(env_name, None)
            if option == "local-en":
                _, pages = page_info(window, pdf)
                if pages is None:
                    raise RuntimeError("선택한 PDF의 쪽수를 읽지 못했습니다.")
                child_env.update(VOICE_PDF_PATH=str(pdf), VOICE_PAGE_COUNT=str(pages))
                GLib.idle_add(self.report, f"{pdf.name} · 1~{pages}쪽. 예: twelve, one two, next, previous")
            elif self.local_only or option.startswith("gemini-") or option == "jev-tools-ko":
                flags = [*flags, "--pdf", str(pdf)]
                info = ("이 Pi에서 제목과 별칭을 찾습니다." if self.local_only else {
                    "jev-tools-ko": "Pi에서 받아쓴 명령을 Jev가 판단합니다. 내용 찾기는 Flash-Lite가 이어서 처리합니다.",
                    "gemini-decisions-tools-ko": "Pi에서 받아쓴 명령을 Gemini Decisions가 판단합니다. 내용 찾기는 Flash-Lite가 이어서 처리합니다.",
                    "gemini-flash-lite-ko": "Gemini 3.5 Flash-Lite가 녹음 원음을 직접 해석합니다.",
                }.get(option, "Gemini가 원음으로 도구를 선택합니다. 자료 찾기와 시간 설정만 도구별로 한 번 더 판단합니다."))
                GLib.idle_add(self.report, f"발표 자료: {pdf.name}. {info}")
            if not self.stop_requested.is_set():
                with subprocess.Popen(
                    ["bash", str(DESKTOP / "run-tests.sh"), "voice", language, *flags], cwd=PROJECT,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", bufsize=1,
                    env=child_env,
                    start_new_session=True,
                ) as process:
                    self.voice = process
                    if self.stop_requested.is_set():
                        self.stop_voice()
                    before = None
                    for line in process.stdout:
                        log_path = Path.home() / ".cache/voice-remote/last-voice.log"
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        with log_path.open("a", encoding="utf-8") as saved_log:
                            saved_log.write(line)
                        status = None
                        if "Ready." in line:
                            status = f"짧게 클릭: 다음 · 더블클릭: 이전 · 길게 누르고 LED 켜지면 ‘{example}’ 발화"
                        elif match := re.fullmatch(r"Button (NEXT|PREVIOUS) keys sent\s*", line):
                            status = f"버튼 조작: {'다음' if match[1] == 'NEXT' else '이전'} 슬라이드 키 전송"
                            page, total = page_info(window, pdf)
                            if page is not None:
                                status += f" · 현재 화면: {page}/{total}쪽"
                            line = status
                        elif line.startswith("MicStats "):
                            try:
                                stats = json.loads(line.removeprefix("MicStats "))
                                line = (f"USB 계측 · 활성 구간 {stats['active_windows']}/{stats['windows']}"
                                        f" · 최대 {stats['peak_pct']}% · 클리핑 {stats['clip_windows']}구간")
                            except (ValueError, KeyError, TypeError):
                                pass  # Preserve the raw diagnostic in the log.
                        elif line.startswith("MicWarning "):
                            line = status = line.removeprefix("MicWarning ").strip()
                        elif "Recording started" in line:
                            status = "녹음 중. 말한 뒤 버튼을 떼세요."
                        elif "Recording stopped" in line:
                            before, _ = page_info(window, pdf)
                            status = "녹음 완료. 음성 명령을 확인하는 중"
                        elif line.startswith("TimerStatus "):
                            try:
                                GLib.idle_add(self.show_timer, json.loads(line[len("TimerStatus "):]))
                            except (ValueError, KeyError, TypeError):
                                GLib.idle_add(self.report, "타이머 상태를 읽지 못했습니다.")
                            continue
                        elif line.startswith("TimerEvent "):
                            event = line.strip().split()[-1]
                            status = ({"MILESTONE_180": "발표 시간 3분 남음", "MILESTONE_120": "발표 시간 2분 남음",
                                       "MILESTONE_60": "발표 시간 1분 남음", "FINISHED": "발표 시간 종료",
                                       "IDLE_RESET": "미사용 타이머 초기화"}.get(event, event))
                            line = status
                        elif line.startswith("ToolResult "):
                            result = json.loads(line[len("ToolResult "):])
                            selected = result["command"]
                            if not result["executed"]:
                                status = "판단 결과: 실행할 명령 없음" if selected is None else "PDF 창이 바뀌어 실행하지 못했습니다."
                            else:
                                action = selected["action"]
                                target = {"next_slide": "NEXT", "previous_slide": "PREVIOUS",
                                          "first_slide": "1"}.get(action)
                                if action == "last_slide":
                                    target = str(page_info(window, pdf)[1])
                                elif action == "go_to_page":
                                    target = str(selected["value"])
                                if target:
                                    status = confirm_move(window, selected["page_before"], target, pdf)
                                else:
                                    status = {"fullscreen": "전체화면 전환 키 전송", "zoom_in": "확대 키 전송",
                                              "zoom_out": "축소 키 전송", "set_timer": "발표 시간 설정 · 시작하지 않고 대기",
                                              "set_start_timer": "시간 설정 후 타이머 시작", "start_timer": "타이머 시작 / 재개",
                                              "pause_timer": "타이머 일시정지", "reset_timer": "타이머 초기화",
                                              "timer_status": "남은 시간 표시"}.get(action, action)
                                    if selected.get('value') is not None:
                                        status += f" · {selected['value']}초"
                                status += f" ({result['after_release_ms'] / 1000:.2f}초)"
                            line = status
                        elif line.startswith("ToolError "):
                            status = line[len("ToolError "):].strip()
                        elif "판단 실패" in line:
                            status = line.strip()
                        elif line.startswith(("받아쓰기 생략:", "명령 처리 생략:")):
                            status = line.strip()
                        elif line.startswith("PDF window unavailable"):
                            status = "PDF 창을 찾지 못해 이동 키를 보내지 않았습니다."
                        elif "No valid page command" in line:
                            page, total = page_info(window, pdf)
                            status = "이동 키를 보내지 않았습니다."
                            if page is not None:
                                status += f" 현재 화면: {page}/{total}쪽"
                            line = status
                        elif match := re.fullmatch(r"Page (NEXT|PREVIOUS|\d+) keys sent (\d+) ms after release\s*", line):
                            status = confirm_move(window, before, match[1], pdf)
                            line = f"{line.rstrip()}\n{status}"
                            status += f" (버튼을 뗀 뒤 키 전송까지 {int(match[2]) / 1000:.2f}초)"
                        GLib.idle_add(self.report, line, status)
                    if process.wait() and not self.stop_requested.is_set():
                        summary = "음성 테스트가 중단됐습니다. 위 로그를 확인하세요."
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            summary = f"음성 테스트 실패: {error}"
        finally:
            self.voice = None
            GLib.idle_add(self.finish_voice, summary)

    def finish_voice(self, summary):
        if self.closed:
            return
        self.voice_on = False
        self.update_buttons()
        self.report(summary, summary)

    def stop_voice(self):
        self.stop_requested.set()
        process = self.voice
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def on_close(self, _window):
        self.closed = True
        self.stop_voice()
        if self.viewer and self.viewer.poll() is None:
            self.viewer.terminate()
        if self.voice_thread is not None:
            self.voice_thread.join(timeout=3)
        GLib.source_remove(self.timer_tick)
        self.timer_led.close()
        self.timer_bridge.close()
        self.timer_overlay.close()


def activate(application):
    window = application.get_active_window()
    if window is None:
        styles = Gtk.CssProvider()
        styles.load_from_data(b"""
          * { font-family: NanumGothic, sans-serif; }
          .heading { font-size: 20px; font-weight: bold; }
          .status { background: #edf4fb; color: #172d46; padding: 10px; border-radius: 5px; }
          button { min-height: 36px; }
          textview { font-family: 'DejaVu Sans Mono', NanumGothic, monospace; font-size: 12px; }
        """)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), styles,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = TestWindow(application, application.get_application_id() == "kr.team8.VoiceRemoteLocal")
        window.show_all()
    window.present()


if __name__ == "__main__":
    app_id = "kr.team8.VoiceRemoteLocal" if sys.argv[1:] == ["--local"] else "kr.team8.VoiceRemoteTest"
    app = Gtk.Application(application_id=app_id)
    app.connect("activate", activate)
    raise SystemExit(app.run([sys.argv[0]]))
