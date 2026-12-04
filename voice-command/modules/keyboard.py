"""Linux /dev/uinput으로 MuPDF 단축키를 보낸다."""
import sys
import time


class VirtualKeyboard:
    def __init__(self):
        self.device = None

    def open(self):
        if self.device is not None:
            return
        if sys.platform != "linux":
            raise OSError("가상 키보드는 Linux /dev/uinput이 필요합니다.")
        try:
            from evdev import UInput, ecodes
        except ImportError as error:
            raise OSError("가상 키보드에 evdev가 필요합니다.") from error
        self.ecodes = ecodes
        self.device = UInput(name="Voice Command")
        time.sleep(1)  # 데스크톱이 장치를 인식할 시간

    def close(self):
        if self.device is not None:
            self.device.close()
            self.device = None

    def _tap(self, code):
        self.device.write(self.ecodes.EV_KEY, code, 1)
        self.device.syn()
        self.device.write(self.ecodes.EV_KEY, code, 0)
        self.device.syn()

    def send_command(self, command):
        if self.device is None:
            raise OSError("가상 키보드를 먼저 열어 주세요.")
        key = self.ecodes
        if type(command) is int:
            if not 1 <= command <= 9999:
                raise ValueError("쪽 번호는 1~9999여야 합니다.")
            for digit in str(command):
                self._tap(key.ecodes["KEY_" + digit])
            self._tap(key.KEY_G)
        elif command == "ZOOM_IN":
            self.device.write(key.EV_KEY, key.KEY_LEFTSHIFT, 1)
            try:
                self.device.syn()
                self._tap(key.KEY_EQUAL)
            finally:
                self.device.write(key.EV_KEY, key.KEY_LEFTSHIFT, 0)
                self.device.syn()
        else:
            shortcuts = {"NEXT": key.KEY_PAGEDOWN, "PREVIOUS": key.KEY_PAGEUP,
                         "FULLSCREEN": key.KEY_F, "ZOOM_OUT": key.KEY_MINUS}
            self._tap(shortcuts[command])
        return True
