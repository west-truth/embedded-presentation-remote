"""설정값과 두 Gemini 단계가 함께 사용하는 키 파일."""
from dataclasses import dataclass, replace
import json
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


def settings_path():
    return gemini_key_path().with_name("settings.json")


def update_settings(settings, values):
    changes = {}
    for name in ("pdf_path", "model_dir"):
        if name in values:
            value = values[name]
            if value is None or value == "":
                changes[name] = None
            elif isinstance(value, str) and "\0" not in value and len(value) <= 4096:
                changes[name] = Path(value).expanduser()
            else:
                raise ValueError(f"{name}에 경로를 입력하세요.")
    if "alsa_device" in values:
        device = values["alsa_device"]
        if not isinstance(device, str) or not device.strip() or len(device) > 256 or "\0" in device:
            raise ValueError("ALSA 장치 이름을 입력하세요.")
        changes["alsa_device"] = device.strip()
    for name, allowed in (("timer_led_pin", range(28)), ("stt_threads", range(1, 9))):
        if name in values:
            value = values[name]
            if type(value) is not int or value not in allowed:
                raise ValueError(f"{name}에 {'0~27' if name == 'timer_led_pin' else '1~8'}을 입력하세요.")
            changes[name] = value
    if changes.get("timer_led_pin") in (settings.button_pin, settings.recording_led_pin):
        raise ValueError("타이머 LED에 버튼이나 녹음 LED의 핀을 사용할 수 없습니다.")
    return replace(settings, **changes)


def settings_values(settings):
    return {"pdf_path": str(settings.pdf_path) if settings.pdf_path else None,
            "alsa_device": settings.alsa_device, "timer_led_pin": settings.timer_led_pin,
            "stt_threads": settings.stt_threads,
            "model_dir": str(settings.model_dir) if settings.model_dir else None}


def load_settings(path=None):
    path = settings_path() if path is None else Path(path)
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    if not isinstance(values, dict):
        raise ValueError("환경 설정 파일에는 JSON 객체가 필요합니다.")
    return update_settings(Settings(), values)


def save_settings(settings, path=None):
    path = settings_path() if path is None else Path(path)
    write_atomic(path, json.dumps(settings_values(settings), ensure_ascii=False, indent=2))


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


def masked_key(key):
    if not key:
        return None
    return key[:4] + "••••" + key[-4:] if len(key) > 8 else "••••"


def redact_key(value, key):
    if not key:
        return value
    if isinstance(value, dict):
        return {name: redact_key(item, key) for name, item in value.items()}
    if isinstance(value, list):
        return [redact_key(item, key) for item in value]
    if isinstance(value, str) and (value == key or len(key) > 8):
        return value.replace(key, masked_key(key))
    return value


def save_gemini_key(value):
    """빈 문자열은 현재 키 파일을 삭제한다. 환경 변수와 기존 키는 읽기 전용이다."""
    path = gemini_key_path()
    value = value.strip()
    if not value:
        path.unlink(missing_ok=True)
        return
    write_atomic(path, value)


def write_atomic(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    staged = Path(file.name)
    try:
        with file:
            file.write(value + "\n")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
