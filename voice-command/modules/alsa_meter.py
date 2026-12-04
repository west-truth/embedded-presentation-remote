"""amixer로 USB 마이크 드라이버의 PCM 컨트롤을 읽는다."""
from dataclasses import dataclass
import subprocess
import sys

from .config import DEFAULT_ALSA_DEVICE

STREAM_STATS = "Mic Stream Stats"
ENERGY_THRESHOLD = "Mic Energy Threshold"


@dataclass(frozen=True)
class MicStreamStats:
    capture_seq: int
    pcm_frames: int
    total_windows: int
    active_windows: int
    clip_windows: int
    stream_peak: int
    stream_clipped: int
    stream_rate: int
    max_run_windows: int | None = None

    @property
    def supported(self):
        return self.stream_rate > 0

    @property
    def peak_percent(self):
        return 100 * self.stream_peak / 32768

    @property
    def clipped_samples(self):
        return self.stream_clipped

    @property
    def max_run_ms(self):
        return None if self.max_run_windows is None else self.max_run_windows * 20


def parse_alsa_target(alsa_device):
    plugin, _, options = alsa_device.strip().partition(":")
    if plugin not in ("hw", "plughw", "default", "sysdefault"):
        return alsa_device.strip(), 0
    fields = {}
    for index, option in enumerate(options.split(",")):
        name, equals, value = option.strip().partition("=")
        if equals:
            fields[name.upper()] = value
        elif index == 0:
            fields["CARD"] = name
        elif index == 1:
            fields["DEV"] = name
    return fields.get("CARD") or "default", int(fields.get("DEV", 0))


def mixer_values(output):
    for line in output.splitlines():
        if line.strip().startswith(": values="):
            return [int(n) for n in line.split("=", 1)[1].split(",")]
    raise ValueError("마이크 설정값을 읽지 못했습니다.")


class AlsaStreamMeter:
    def __init__(self, alsa_device=DEFAULT_ALSA_DEVICE):
        self.card, self.device = parse_alsa_target(alsa_device)
        self.command = ["amixer"]
        if self.card != "default":
            self.command += ["-c", self.card]
        self.available = self.supports(STREAM_STATS)

    def mixer(self, *args):
        if sys.platform != "linux":
            raise OSError("ALSA는 Linux에서 사용할 수 있습니다.")
        return subprocess.check_output(self.command + list(args), text=True, errors="replace",
                                       stderr=subprocess.DEVNULL, timeout=2)

    def control(self, action, name, *values):
        return self.mixer(action, f"iface=PCM,name={name},device={self.device}", *values)

    def supports(self, name):
        try:
            self.control("cget", name)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    def read_stats(self):
        if self.available:
            try:
                return MicStreamStats(*mixer_values(self.control("cget", STREAM_STATS)))
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                return None
        return None

    def set_energy_threshold(self, threshold):
        if self.available:
            try:
                self.control("cset", ENERGY_THRESHOLD, str(threshold))
                return True
            except (OSError, subprocess.SubprocessError):
                pass
        return False
