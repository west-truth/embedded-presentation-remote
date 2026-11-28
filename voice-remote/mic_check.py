"""Measure speech and verify the ALSA capture gain using the USB mic meter."""
from dataclasses import dataclass
import math
import re
import select
import subprocess

import numpy as np


CARD = "Device"
STATS = "iface=PCM,name=Mic Check Stats,device=0"
GAIN = "name=Mic Capture Volume"
MIXER_NAME = "Mic"
RATE = 48000
CAPTURE_SECONDS = 5
NOISE_SECONDS = 1
FRAME_SAMPLES = RATE // 50  # 20 ms
TARGET_PEAK_DBFS = -6.0
PEAK_TOLERANCE_DB = 3.0
MAX_SPEECH_CLIP_PERCENT = 0.1


@dataclass(frozen=True)
class SpeechLevels:
    noise_dbfs: float
    speech_seconds: float
    peak_dbfs: float | None = None
    clip_percent: float = 0.0


def mixer(*args):
    return subprocess.check_output(
        ["amixer", "-c", CARD, *args], text=True
    )


def values(mixer_output):
    for line in mixer_output.splitlines():
        if line.strip().startswith(": values="):
            return [int(n) for n in line.split("=")[1].split(",")]
    raise ValueError("마이크 설정값을 읽지 못했습니다.")


def capture_pcm():
    print("배경 소음을 재는 중입니다. 말하기 안내가 나올 때까지 잠깐 기다려주세요.", flush=True)
    with subprocess.Popen([
        "arecord", "-q", "--fatal-errors", "-D", "hw:Device,0", "-f", "S16_LE",
        "-c", "1", "-r", str(RATE), "-t", "raw", "-d", str(CAPTURE_SECONDS), "-",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0) as capture:
        quiet = bytearray()
        quiet_size = NOISE_SECONDS * RATE * 2
        while len(quiet) < quiet_size:
            if not select.select([capture.stdout], [], [], 3)[0]:
                capture.kill()
                capture.communicate()
                raise ValueError("마이크 입력을 받지 못했습니다.")
            chunk = capture.stdout.read(quiet_size - len(quiet))
            if not chunk:
                break
            quiet.extend(chunk)
        if len(quiet) == quiet_size:
            print("지금 평소 발표 거리와 목소리로 한 문장을 말해주세요.", flush=True)
        try:
            remaining, errors = capture.communicate(timeout=CAPTURE_SECONDS + 3)
        except subprocess.TimeoutExpired as error:
            capture.kill()
            capture.communicate()
            raise ValueError("마이크 녹음이 제시간에 끝나지 않았습니다.") from error
        if capture.returncode:
            raise ValueError(errors.decode(errors="replace").strip() or "마이크 녹음에 실패했습니다.")
    pcm = bytes(quiet) + remaining
    if len(pcm) != 2 * RATE * CAPTURE_SECONDS:
        raise ValueError("마이크에서 5초 분량을 받지 못했습니다.")
    return pcm


def analyze_pcm(pcm):
    frames = np.frombuffer(pcm, dtype="<i2").reshape(-1, FRAME_SAMPLES)
    samples = frames.astype(np.float32) / 32768
    rms = np.sqrt(np.mean(samples ** 2, axis=1))
    quiet_frames = NOISE_SECONDS * RATE // FRAME_SAMPLES
    noise = max(float(np.median(rms[:quiet_frames])), 1 / 32768)
    noise_dbfs = 20 * math.log10(noise)
    # Require speech to rise above the measured noise and the minimum usable input.
    minimum_speech = max(noise * 10 ** (9 / 20), 10 ** (-50 / 20))
    active = rms[quiet_frames:] >= minimum_speech
    speech_seconds = float(np.count_nonzero(active) * FRAME_SAMPLES / RATE)
    if speech_seconds < 0.4:
        return SpeechLevels(noise_dbfs, speech_seconds)
    speech_frames = frames[quiet_frames:][active]
    frame_peaks = np.max(np.abs(samples[quiet_frames:][active]), axis=1)
    peak_dbfs = 20 * math.log10(float(np.percentile(frame_peaks, 95)))
    clipped = np.count_nonzero((speech_frames == -32768) | (speech_frames == 32767))
    return SpeechLevels(noise_dbfs, speech_seconds, peak_dbfs, 100 * clipped / speech_frames.size)


def measure():
    pcm = capture_pcm()
    peak, clipped, total = values(mixer("cget", STATS))
    if total != CAPTURE_SECONDS * RATE:
        raise ValueError(f"드라이버가 5초 분량을 받지 못했습니다 ({total} 샘플). 다시 실행해주세요.")
    print(f"드라이버 측정 · 최대 입력 {100 * peak / 32768:.1f}% · 전체 잘림 {clipped}/{total}")
    levels = analyze_pcm(pcm)
    if levels.peak_dbfs is None:
        print(f"말한 구간 {levels.speech_seconds:.1f}초 · 배경 소음 {levels.noise_dbfs:.1f} dBFS")
    else:
        print(f"말한 구간 {levels.speech_seconds:.1f}초 · 큰 말소리 {levels.peak_dbfs:.1f} dBFS · "
              f"말소리 잘림 {levels.clip_percent:.2f}%")
    return levels


def gain_db():
    level = re.search(r"\[(-?\d+(?:\.\d+)?)dB\]", mixer("sget", MIXER_NAME))
    if level is None:
        raise ValueError("마이크 게인의 dB 값을 읽지 못했습니다.")
    return float(level.group(1))


def calibrate(start_setting, start_db, bounds=None):
    current_db = start_db
    adjusted = False
    accepted = False
    lower_limit = TARGET_PEAK_DBFS - PEAK_TOLERANCE_DB
    upper_limit = TARGET_PEAK_DBFS + PEAK_TOLERANCE_DB
    print(f"큰 말소리 목표 · {lower_limit:.0f}~{upper_limit:.0f} dBFS")
    try:
        for attempt in range(3):
            levels = measure()
            if levels.peak_dbfs is None:
                print("말소리가 충분히 잡히지 않았습니다. 말하기 안내가 나온 뒤 한 문장을 말해주세요.")
                return
            clipped = levels.clip_percent >= MAX_SPEECH_CLIP_PERCENT
            if not clipped and lower_limit <= levels.peak_dbfs <= upper_limit:
                accepted = True
                print(f"보정 완료 · 적용 게인 {current_db:.2f} dB · 큰 말소리 {levels.peak_dbfs:.1f} dBFS")
                return
            if attempt == 2:
                print("세 번 측정했지만 큰 말소리가 목표 범위에 들지 않았습니다.")
                return
            # If clipped, the true peak is unknown. First lower gain enough to
            # leave the requested headroom relative to the digital ceiling.
            correction_db = TARGET_PEAK_DBFS if clipped else TARGET_PEAK_DBFS - levels.peak_dbfs
            requested_db = current_db + correction_db
            if bounds is not None:
                requested_db = max(bounds[0], min(bounds[1], requested_db))
            if requested_db == current_db:
                gain_limit_message(correction_db)
                return
            reason = "말소리 잘림 감지" if clipped else "측정값과 목표 비교"
            print(f"{reason} · 게인 {requested_db - current_db:+.1f} dB 조절을 시험합니다.")
            adjusted = True
            mixer("--", "sset", MIXER_NAME, f"{requested_db:.2f}dB", "capture")
            applied_db = gain_db()
            if applied_db == current_db:
                gain_limit_message(correction_db)
                return
            print(f"시험 게인 {current_db:.2f} → {applied_db:.2f} dB. 같은 거리와 목소리로 다시 확인합니다.", flush=True)
            current_db = applied_db
    finally:
        if not accepted and adjusted:
            mixer("cset", GAIN, str(start_setting))
            if values(mixer("cget", GAIN))[0] != start_setting:
                raise ValueError("시작 마이크 게인을 복원하지 못했습니다.")
            print(f"보정을 완료하지 못해 시작 게인 {start_db:.2f} dB로 복원했습니다.", flush=True)


def gain_limit_message(correction_db):
    distance = "멀리" if correction_db < 0 else "가까이"
    print(f"마이크 게인을 더 조절하기 어렵습니다. 마이크를 조금 {distance} 두고 다시 보정해주세요.")


def main():
    mixer("cget", STATS)  # 팀 드라이버가 설치됐는지 녹음 전에 확인한다.
    agc = subprocess.run(["amixer", "-c", CARD, "sset", "Auto Gain Control", "off"],
                         capture_output=True, text=True)
    if agc.returncode == 0:
        print("자동 증폭을 껐습니다. 발표할 거리에서 평소 목소리로 말해주세요.", flush=True)
    gain_info = mixer("cget", GAIN)
    start_setting = values(gain_info)[0]
    range_match = re.search(r"min=(-?\d+(?:\.\d+)?)dB,max=(-?\d+(?:\.\d+)?)dB", gain_info)
    bounds = tuple(map(float, range_match.groups())) if range_match else None
    start_db = gain_db()
    print(f"시작 마이크 게인 {start_db:.2f} dB")
    calibrate(start_setting, start_db, bounds)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        raise SystemExit(f"마이크 점검 중단: {error}") from None
