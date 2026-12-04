"""마이크 발화 레벨을 측정하고 ALSA 게인과 커널 에너지 기준을 보정한다."""
from dataclasses import dataclass
import math
import re
import select
import subprocess
import sys
import time

from .alsa_meter import AlsaStreamMeter, mixer_values
from .config import DEFAULT_ALSA_DEVICE

GAIN = "name=Mic Capture Volume"
AGC = "Auto Gain Control"
RATE = 48000
CAPTURE_SECONDS = 5
FRAME_SAMPLES = RATE // 50  # 20ms
TARGET_PEAK_DBFS = -12
PEAK_TOLERANCE_DB = 3
UNSTABLE_NOISE_DBFS = -45


@dataclass(frozen=True)
class SpeechLevels:
    noise_dbfs: float
    speech_seconds: float
    peak_dbfs: float | None = None
    clip_percent: float = 0.0
    max_dbfs: float | None = None
    noise_unstable: bool = False


@dataclass(frozen=True)
class CalibrationResult:
    ok: bool
    message: str
    gain_db: float | None = None
    peak_dbfs: float | None = None
    energy_threshold: int | None = None
    threshold_applied: bool = False
    noise_rms: float | None = None


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise ValueError("마이크 보정을 종료했습니다.")


def minimum_speech_level(noise):
    return max(noise * 10 ** (9 / 20), 10 ** (-50 / 20))


def analyze_pcm(pcm):
    import numpy as np

    if len(pcm) <= RATE * 2 or len(pcm) % (FRAME_SAMPLES * 2):
        raise ValueError("배경 소음 1초와 이후 20ms 단위의 PCM이 필요합니다.")
    frames = np.frombuffer(pcm, dtype="<i2").reshape(-1, FRAME_SAMPLES)
    samples = frames.astype(np.float32) / 32768
    frames_ac = samples - np.mean(samples, axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames_ac ** 2, axis=1))
    quiet_frames = RATE // FRAME_SAMPLES
    background = rms[:quiet_frames]
    noise = max(float(np.median(background)), 1 / 32768)
    noise_p90 = float(np.percentile(background, 90))
    noise_unstable = noise_p90 >= max(noise * 10 ** (12 / 20), 10 ** (UNSTABLE_NOISE_DBFS / 20))
    noise_dbfs = 20 * math.log10(noise)
    active = rms[quiet_frames:] >= minimum_speech_level(noise)
    speech_seconds = float(np.count_nonzero(active) * FRAME_SAMPLES / RATE)
    if speech_seconds < 0.4:
        return SpeechLevels(noise_dbfs, speech_seconds, noise_unstable=noise_unstable)

    speech = frames[quiet_frames:][active]
    ac_peaks = np.max(np.abs(frames_ac[quiet_frames:][active]), axis=1)
    raw_peak = np.max(np.abs(samples[quiet_frames:][active]))
    clipped = np.count_nonzero((speech == -32768) | (speech == 32767))
    return SpeechLevels(noise_dbfs, speech_seconds,
                        20 * math.log10(float(np.percentile(ac_peaks, 95))),
                        100 * clipped / speech.size, 20 * math.log10(float(raw_peak)),
                        noise_unstable)


def capture_pcm(device, progress, cancel=None):
    progress("배경 소음을 측정합니다. 안내가 나올 때까지 기다려 주세요.")
    command = ["arecord", "-q", "--fatal-errors", "-D", device, "-f", "S16_LE", "-c", "1",
               "-r", str(RATE), "-t", "raw", "-d", str(CAPTURE_SECONDS), "-"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0) as capture:
        quiet = bytearray()
        deadline = time.monotonic() + 3
        try:
            while len(quiet) < RATE * 2:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise ValueError("마이크 입력을 받지 못했습니다.")
                if not select.select([capture.stdout], [], [], .2)[0]:
                    continue
                chunk = capture.stdout.read(RATE * 2 - len(quiet))
                if not chunk:
                    break
                quiet.extend(chunk)
            if len(quiet) == RATE * 2:
                progress("지금 평소 발표 거리와 목소리로 한 문장을 말해 주세요.")
            deadline = time.monotonic() + CAPTURE_SECONDS + 3
            while True:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise ValueError("마이크 녹음이 제시간에 끝나지 않았습니다.")
                try:
                    rest, errors = capture.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if capture.poll() is None:
                capture.kill()
                capture.communicate()
        if capture.returncode:
            raise ValueError(errors.decode(errors="replace").strip() or "녹음에 실패했습니다.")
    pcm = bytes(quiet) + rest
    if len(pcm) != 2 * RATE * CAPTURE_SECONDS:
        raise ValueError("마이크에서 5초 분량을 받지 못했습니다.")
    return pcm


def measure(meter, device, progress, cancel=None):
    before = meter.read_stats()
    pcm = capture_pcm(device, progress, cancel)
    after = meter.read_stats()
    if (after is None or not after.supported or
            (before is not None and after.capture_seq == before.capture_seq)):
        raise ValueError("이번 녹음의 드라이버 통계를 받지 못했습니다.")
    # USB URB는 arecord가 5초 분량을 읽고 멈추는 동안 추가 프레임을 받을 수 있다.
    if after.pcm_frames < CAPTURE_SECONDS * RATE:
        raise ValueError(f"드라이버가 5초 분량을 받지 못했습니다 ({after.pcm_frames} 프레임).")
    progress(f"드라이버 측정 · 최대 입력 {after.peak_percent:.1f}% · 전체 잘림 {after.clipped_samples}/{after.pcm_frames}")
    levels = analyze_pcm(pcm)
    progress(f"발화 {levels.speech_seconds:.1f}초 · 배경 소음 {levels.noise_dbfs:.1f} dBFS")
    if levels.noise_unstable:
        progress("첫 1초의 배경 소음이 불안정했습니다. 조용한 상태에서 다시 보정하면 더 정확합니다.")
    if levels.peak_dbfs is not None:
        progress(f"큰 말소리 {levels.peak_dbfs:.1f} dBFS · 말소리 잘림 {levels.clip_percent:.2f}%")
    return levels


def gain_db(meter):
    match = re.search(r"\[(-?\d+(?:\.\d+)?)dB\]", meter.mixer("sget", "Mic"))
    if not match:
        raise ValueError("마이크 게인의 dB 값을 읽지 못했습니다.")
    return float(match[1])


def calibrate(alsa_device=DEFAULT_ALSA_DEVICE, progress=print):
    """진행 메시지를 콜백으로 보내고 목표 도달 여부를 반환한다."""
    return run_calibration(alsa_device, progress).ok


def run_calibration(alsa_device=DEFAULT_ALSA_DEVICE, progress=print, cancel=None):
    """게인, 피크, 적용된 커널 임계치를 웹 UI에 전달한다."""
    try:
        return _calibrate(alsa_device, progress, cancel)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        message = f"마이크 보정 중단 · {error}"
        progress(message)
        return CalibrationResult(False, message)


def _calibrate(alsa_device, progress, cancel):
    check_cancel(cancel)
    if sys.platform != "linux":
        raise OSError("마이크 보정에는 Linux ALSA가 필요합니다.")
    meter = AlsaStreamMeter(alsa_device)
    if not meter.available:
        raise OSError("커널 Mic Stream Stats 컨트롤을 찾지 못했습니다.")
    device = alsa_device if meter.card == "default" else f"hw:{meter.card},{meter.device}"
    try:
        agc_states = set(re.findall(r"\[(on|off)\]", meter.mixer("sget", AGC)))
    except subprocess.CalledProcessError:
        agc_states = set()

    info = meter.mixer("cget", GAIN)
    start_setting = mixer_values(info)[0]
    start_db = current_db = gain_db(meter)
    db_range = re.search(r"min=(-?\d+(?:\.\d+)?)dB,max=(-?\d+(?:\.\d+)?)dB", info)
    settings = re.search(r"min=(-?\d+),max=(-?\d+),step=(\d+)", info)
    bounds = tuple(map(float, db_range.groups())) if db_range else None
    margin = 0.0
    if bounds and settings:
        low, high, step = map(int, settings.groups())
        if high > low:
            margin = (bounds[1] - bounds[0]) * max(1, step) / (2 * (high - low))
    lower = TARGET_PEAK_DBFS - PEAK_TOLERANCE_DB - margin
    upper = TARGET_PEAK_DBFS + PEAK_TOLERANCE_DB + margin
    progress(f"시작 게인 {start_db:.2f} dB · 큰 말소리 목표 "
             f"{TARGET_PEAK_DBFS - PEAK_TOLERANCE_DB}~{TARGET_PEAK_DBFS + PEAK_TOLERANCE_DB} dBFS")

    changed = accepted = False
    restore_agc = agc_states == {"on"}
    try:
        if restore_agc:
            meter.mixer("sset", AGC, "off")
            progress("자동 증폭을 껐습니다.")
        for attempt in range(3):
            check_cancel(cancel)
            levels = measure(meter, device, progress, cancel)
            check_cancel(cancel)
            if levels.peak_dbfs is None:
                return CalibrationResult(False, "말소리를 충분히 감지하지 못했습니다.", start_db)
            clipped = levels.clip_percent >= .1
            if not clipped and lower <= levels.peak_dbfs <= upper:
                noise_rms = 10 ** (levels.noise_dbfs / 20)
                threshold = round((minimum_speech_level(noise_rms) * 32768) ** 2)
                threshold = min(1 << 30, max(1, threshold))
                threshold_applied = meter.set_energy_threshold(threshold)
                if threshold_applied:
                    progress(f"커널 AC 에너지 기준 적용 · {threshold}")
                    message = f"보정 완료 · 게인 {current_db:.2f} dB"
                else:
                    threshold = None
                    message = f"게인 보정 완료 · 커널 임계치 적용 실패 · 게인 {current_db:.2f} dB"
                accepted = True
                progress(message)
                return CalibrationResult(True, message, current_db, levels.peak_dbfs, threshold,
                                         threshold_applied, noise_rms)
            if attempt == 2:
                break

            correction = TARGET_PEAK_DBFS if clipped else TARGET_PEAK_DBFS - levels.peak_dbfs
            if correction > 0:
                headroom = TARGET_PEAK_DBFS + PEAK_TOLERANCE_DB - margin - levels.max_dbfs
                correction = min(correction, max(0.0, headroom))
                if correction <= margin:
                    break
            target = current_db + correction
            if bounds:
                target = max(bounds[0], min(bounds[1], target))
            if target == current_db:
                break
            changed = True
            meter.mixer("--", "sset", "Mic", f"{target:.2f}dB", "capture")
            applied_db = gain_db(meter)
            if applied_db == current_db:
                break
            progress(f"시험 게인 {current_db:.2f} → {applied_db:.2f} dB · 다시 측정합니다.")
            current_db = applied_db
        message = "큰 말소리가 목표 범위에 들지 않았습니다."
        progress(message)
        return CalibrationResult(False, message, start_db, levels.peak_dbfs)
    finally:
        if not accepted:
            try:
                if changed or restore_agc:
                    meter.mixer("cset", GAIN, str(start_setting))
                    if mixer_values(meter.mixer("cget", GAIN))[0] != start_setting:
                        raise ValueError("시작 마이크 게인을 복원하지 못했습니다.")
                    progress(f"시작 게인 {start_db:.2f} dB로 복원했습니다.")
            finally:
                if restore_agc:
                    meter.mixer("sset", AGC, "on")
                    progress("자동 증폭을 원래 상태로 복원했습니다.")
