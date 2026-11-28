"""Local API key files shared by the test window and voice commands."""
from pathlib import Path
from tempfile import NamedTemporaryFile

API_KEY_ENV = {"gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


def key_path(provider):
    return Path.home() / ".config" / "voice-remote" / f"{provider}.key"


def load_saved_key(provider):
    try:
        return key_path(provider).read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return ""


def save_key(provider, value):
    path = key_path(provider)
    if not value:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            temporary.write(value + "\n")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
