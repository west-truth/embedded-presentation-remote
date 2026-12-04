"""설정값과 두 Gemini 단계가 함께 사용하는 키 파일."""
from dataclasses import dataclass
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ALSA_DEVICE = "plughw:CARD=Device,DEV=0"


@dataclass
class Settings:
    pdf_path: Path | None = None
    alsa_device: str = DEFAULT_ALSA_DEVICE
    model_dir: Path | None = None
    stt_threads: int = 2
    gpio_chip: str = "/dev/gpiochip0"
    button_pin: int = 17
    recording_led_pin: int = 18
    timer_led_pin: int = 23


def gemini_key_path():
    return Path.home() / ".config" / "voice-command" / "gemini.key"


def load_gemini_key():
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    path = gemini_key_path()
    for candidate in (path, path.parent.parent / "voice-remote" / "gemini.key"):
        try:
            key = candidate.read_text(encoding="utf-8-sig").strip()
        except FileNotFoundError:
            continue
        if key:
            return key
    return ""


def save_gemini_key(value):
    """빈 문자열은 현재 키 파일을 삭제한다. 환경 변수와 기존 키는 읽기 전용이다."""
    path = gemini_key_path()
    value = value.strip()
    if not value:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    staged = Path(file.name)
    try:
        with file:
            file.write(value + "\n")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
