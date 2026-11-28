"""USB 마이크를 5초간 점검한다. 실행: python3 mic_check.py"""
import subprocess
import re


CARD = "Device"
STATS = "iface=PCM,name=Mic Check Stats,device=0"
GAIN = "name=Mic Capture Volume"


def mixer(*args):
    return subprocess.check_output(
        ["amixer", "-c", CARD, *args], text=True
    )


def values(mixer_output):
    for line in mixer_output.splitlines():
        if line.strip().startswith(": values="):
            return [int(n) for n in line.split("=")[1].split(",")]
    raise ValueError("마이크 설정값을 읽지 못했습니다.")


def measure():
    print("지금부터 5초 동안 발표 거리에서 한 문장을 말해주세요.", flush=True)
    subprocess.run([
        "arecord", "-q", "--fatal-errors", "-D", "hw:Device,0", "-f", "S16_LE",
        "-c", "1", "-r", "48000", "-t", "raw", "-d", "5", "/dev/null",
    ], check=True)
    peak, clipped, total = values(mixer("cget", STATS))
    if total != 5 * 48000:
        raise ValueError(f"드라이버가 5초 분량을 받지 못했습니다 ({total} 샘플). 다시 실행해주세요.")
    percent = 100 * clipped / total
    print(f"최대 입력 {100 * peak / 32768:.1f}% | 한계 도달 {clipped}/{total} ({percent:.3f}%)")
    return peak, percent


def set_gain(gain):
    mixer("cset", GAIN, str(gain))
    if values(mixer("cget", GAIN))[0] != gain:
        raise ValueError(f"마이크 게인 {gain}을 적용하지 못했습니다.")


def calibrate(start_gain, low, high):
    gain = start_gain
    accepted = False
    try:
        for attempt in range(3):
            peak, percent = measure()
            if peak < 328:
                print("입력이 너무 작습니다. 평소 거리에서 안내가 나온 뒤 다시 말해주세요.")
                return
            if percent < 1:
                accepted = True
                print(f"보정 완료: 게인 {gain}, 입력 한계 도달 {percent:.3f}%.")
                return
            if gain == low or attempt == 2:
                print("입력이 계속 찌그러집니다. 마이크 거리를 조금 늘리고 다시 보정해주세요.")
                return
            # Near the 1% limit, try the next gain setting before a bigger cut.
            step = max(1, round((high - low) / 4)) if percent >= 5 else 1
            previous = gain
            gain = max(low, gain - step)
            set_gain(gain)
            print(f"시험 게인 {previous} → {gain}. 같은 거리와 목소리로 다시 말해주세요.", flush=True)
    finally:
        if not accepted and gain != start_gain:
            set_gain(start_gain)
            print(f"보정을 완료하지 못해 시작 게인 {start_gain}으로 복원했습니다.", flush=True)


def main():
    mixer("cget", STATS)  # 팀 드라이버가 설치됐는지 녹음 전에 확인한다.
    agc = subprocess.run(["amixer", "-c", CARD, "sset", "Auto Gain Control", "off"],
                         capture_output=True, text=True)
    if agc.returncode == 0:
        print("자동 증폭을 껐습니다. 발표할 거리에서 평소 목소리로 말해주세요.", flush=True)
    gain_info = mixer("cget", GAIN)
    start_gain = values(gain_info)[0]
    limits = re.search(r"min=(-?\d+),max=(-?\d+)", gain_info)
    if not limits:
        raise ValueError("마이크의 게인 범위를 확인할 수 없습니다.")
    low, high = map(int, limits.groups())
    print(f"현재 마이크 게인 {start_gain} (범위 {low}~{high})")
    calibrate(start_gain, low, high)


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, ValueError) as error:
        raise SystemExit(f"마이크 점검 중단: {error}") from None
