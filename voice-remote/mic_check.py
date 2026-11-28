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
    gain_info = mixer("cget", GAIN)
    gain = values(gain_info)[0]
    limits = re.search(r"min=(-?\d+),max=(-?\d+)", gain_info)
    if not limits:
        raise ValueError("마이크의 게인 범위를 확인할 수 없습니다.")
    low, high = map(int, limits.groups())
    print(f"현재 마이크 게인 {gain} (범위 {low}~{high})")
    peak, percent = measure()
    if peak < 328:
        print("소리가 너무 작습니다. 마이크 위치를 확인하고 다시 실행해주세요.")
    elif percent < 1:
        print("입력이 반복해서 한계에 닿지 않았습니다. 현재 게인을 유지합니다.")
    elif gain == low:
        print("게인이 이미 최저입니다. 마이크에서 조금 떨어져 말해주세요.")
    else:
        step = max(1, round((high - low) / 16))
        mixer("cset", GAIN, str(max(low, gain - step)))
        new_gain = values(mixer("cget", GAIN))[0]
        if new_gain >= gain:
            raise ValueError("마이크가 더 낮은 게인을 적용하지 않았습니다.")
        print(f"게인을 {gain} → {new_gain}로 낮췄습니다. 같은 문장으로 다시 확인합니다.")
        new_peak, new_percent = measure()
        if new_peak < 328:
            print("두 번째 입력이 너무 작아 비교하기 어렵습니다. 다시 점검해주세요.")
        elif new_percent >= 1:
            print("여전히 입력이 자주 한계에 닿습니다. 거리를 조정하고 다시 점검해주세요.")
        else:
            print("두 번째 녹음의 한계 도달 비율이 기준 아래로 내려갔습니다.")


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, ValueError) as error:
        raise SystemExit(f"마이크 점검 중단: {error}") from None
