"""MuPDF 단축키를 보내는 가상 키보드. python-evdev의 Injecting input 예제를 응용했다."""
import os
import subprocess
import time
from evdev import UInput, ecodes as key


class VirtualKeyboard:
    def __enter__(self):
        self.device = UInput(name="Team8 Voice Remote")
        time.sleep(1)  # 데스크톱이 새 키보드를 발견할 시간
        return self

    def __exit__(self, *args):
        self.device.close()

    def tap(self, code):
        self.device.write(key.EV_KEY, code, 1)  # 키 누르기
        self.device.syn()
        self.device.write(key.EV_KEY, code, 0)  # 키 떼기
        self.device.syn()

    def send_page(self, page):
        if type(page) is not int or not 1 <= page <= 9999:
            raise ValueError("Page outside keyboard range")
        for digit in str(page):
            self.tap(key.ecodes["KEY_" + digit])
        self.tap(key.KEY_G)  # 예: 12g는 MuPDF에서 12쪽

    def step_page(self, direction):
        self.tap({"NEXT": key.KEY_PAGEDOWN, "PREVIOUS": key.KEY_PAGEUP}[direction])

    def send_command(self, command):
        window = os.environ.get("VOICE_PDF_WINDOW")
        if window and not focus_pdf(window):
            return False
        if command in ("NEXT", "PREVIOUS"):
            self.step_page(command)
        elif command == "FULLSCREEN":
            self.tap(key.KEY_F)
        elif command == "ZOOM_IN":
            self.device.write(key.EV_KEY, key.KEY_LEFTSHIFT, 1)
            try:
                self.device.syn()
                self.tap(key.KEY_EQUAL)
            finally:
                self.device.write(key.EV_KEY, key.KEY_LEFTSHIFT, 0)
                self.device.syn()
        elif command == "ZOOM_OUT":
            self.tap(key.KEY_MINUS)
        else:
            self.send_page(command)
        return True


def focus_pdf(window):
    def xd(*args):
        return subprocess.check_output(["xdotool", *args], text=True).strip()

    try:
        title = xd("getwindowname", window)
        if os.environ.get("VOICE_PDF_PATH"):
            name = os.path.basename(os.environ["VOICE_PDF_PATH"])
            return title.startswith(name + " - ") and xd("getwindowfocus") == window
        if not title.startswith("test-slides.pdf - "):
            return False
        if xd("getwindowfocus") != window:
            subprocess.run(["wlrctl", "toplevel", "focus", "title:" + title], timeout=2, check=True)
            for _ in range(20):
                if xd("getwindowfocus") == window:
                    return True
                time.sleep(0.025)
        return xd("getwindowfocus") == window
    except (OSError, subprocess.SubprocessError):
        return False
