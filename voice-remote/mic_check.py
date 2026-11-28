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


def main():
    mixer("cget", STATS)  # 팀 드라이버가 설치됐는지 녹음 전에 확인한다.
    agc = subprocess.run(["amixer", "-c", CARD, "sset", "Auto Gain Control", "off"],
                         capture_output=True, text=True)
    if agc.returncode == 0:
        print("자동 증폭을 껐습니다. 발표할 거리에서 평소 목소리로 말해주세요.", flush=True)
    gain_info = mixer("cget", GAIN)
    gain = values(gain_info)[0]
    limits = re.search(r"min=(-?\d+),max=(-?\d+)", gain_info)
    if not limits:
        raise ValueError("마이크의 게인 범위를 확인할 수 없습니다.")
    low, high = map(int, limits.groups())
    print(f"현재 마이크 게인 {gain} (범위 {low}~{high})")
    for attempt in range(3):
        peak, percent = measure()
        if peak < 328:
            print("소리가 너무 작습니다. 마이크 위치를 확인하고 보정을 다시 눌러주세요.")
            return
        if percent < 1:
            print(f"보정 완료: 게인 {gain}, 입력 한계 도달 {percent:.3f}%. 음성 테스트를 시작하세요.")
            return
        if gain == low:
            print("게인이 이미 최저입니다. 마이크에서 조금 떨어져 말해주세요.")
            return
        if attempt == 2:
            print("아직 소리가 찌그러집니다. 마이크 거리를 조금 늘리고 보정을 다시 눌러주세요.")
            return
        step = max(1, round((high - low) / 4))
        mixer("cset", GAIN, str(max(low, gain - step)))
        new_gain = values(mixer("cget", GAIN))[0]
        if new_gain >= gain:
            raise ValueError("마이크가 더 낮은 게인을 적용하지 않았습니다.")
        print(f"게인을 {gain} → {new_gain}로 낮췄습니다. 같은 문장으로 다시 확인합니다.", flush=True)
        gain = new_gain


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, ValueError) as error:
        raise SystemExit(f"마이크 점검 중단: {error}") from None
