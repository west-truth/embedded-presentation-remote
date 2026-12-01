"""amixer로 USB 마이크 드라이버의 녹음 통계를 읽는다."""
from dataclasses import dataclass
import subprocess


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

    @property
    def supported(self) -> bool:
        return self.stream_rate > 0

    @property
    def peak_percent(self) -> float:
        return 100.0 * self.stream_peak / 32768.0


def parse_alsa_target(alsa_device: str) -> tuple[str, int]:
    target = alsa_device.strip()
    plugin, _, options = target.partition(":")
    if plugin not in ("hw", "plughw", "default", "sysdefault"):
        return target, 0
    fields = {}
    for index, option in enumerate(options.split(",")):
        key, equals, value = option.strip().partition("=")
        if equals:
            fields[key.upper()] = value
        elif index == 0:
            fields["CARD"] = key
        elif index == 1:
            fields["DEV"] = key
    return fields.get("CARD") or "default", int(fields.get("DEV", 0))


class AlsaStreamMeter:
    def __init__(self, alsa_device="plughw:CARD=Device,DEV=0"):
        self.available = False
        try:
            card, self.device = parse_alsa_target(alsa_device)
        except ValueError:
            return
        self.command = ["amixer"]
        if card != "default":
            self.command += ["-c", card]
        self.available = self._mixer("cget", "Mic Stream Stats") is not None

    def _mixer(self, action, name, *values):
        control = f"iface=PCM,name={name},device={self.device}"
        try:
            result = subprocess.run(self.command + [action, control, *values],
                                    capture_output=True, text=True, errors="replace")
        except OSError:
            return None
        if result.returncode == 0:
            return result.stdout
        return None

    def read_stats(self) -> MicStreamStats | None:
        if not self.available:
            return None
        output = self._mixer("cget", "Mic Stream Stats") or ""
        for line in output.splitlines():
            if line.strip().startswith(": values="):
                fields = line.split("=", 1)[1].split(",")
                try:
                    if len(fields) == 8:
                        return MicStreamStats(*[int(n) for n in fields])
                except ValueError:
                    break
        self.available = False
        return None

    def set_energy_threshold(self, threshold_int: int) -> bool:
        if not self.available:
            return False
        return self._mixer("cset", "Mic Energy Threshold", str(threshold_int)) is not None

    def close(self):
        self.available = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
