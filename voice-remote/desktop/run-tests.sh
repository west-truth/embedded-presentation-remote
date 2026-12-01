#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/.."
project=$PWD
python="$project/.venv/bin/python"

prepare_gpio() {
    if [[ ! -d /sys/module/mygpio_output || ! -r /dev/mygpio_output || ! -w /dev/mygpio_output ]]; then
        echo 'GPIO driver unavailable: check /dev/mygpio_output and the board setup in README.md.' >&2
        return 1
    fi
}

prepare_keyboard() {
    if [[ ! -w /dev/uinput ]]; then
        echo 'Virtual keyboard unavailable: check /dev/uinput and the board setup in README.md.' >&2
        return 1
    fi
}

test_led() {
    prepare_gpio
    "$python" - <<'PY'
import errno
import os
import time
import mygpio as gpio

def check_led(pin, seconds):
    try:
        for level in (gpio.HIGH, gpio.LOW):
            gpio.output(pin, level)
            readback = gpio.read_output(pin)
            status = gpio.get_status(pin)
            if readback != level:
                raise SystemExit(f"GPIO{pin} 예상 레벨 {level}, 1바이트 읽기값 {readback}")
            if status.pin != pin or status.level != level or status.mode_name != "MANUAL":
                raise SystemExit(f"GPIO{pin} 예상 상태 '{level} MANUAL', 읽은 상태 {status}")
            if level == gpio.HIGH:
                time.sleep(seconds)
    finally:
        try:
            gpio.output(pin, gpio.LOW)
        finally:
            gpio.close_output(pin)
    print(f"GPIO{pin} ON/OFF 읽기값 및 상태 확인. 실제 LED도 켜졌다 꺼졌는지 확인하세요.")

gpio.setup(18, gpio.OUT)
check_led(18, 2)
timer_pin = int(os.environ.get("VOICE_TIMER_LED_PIN", "23"))
if timer_pin > 0 and timer_pin != 18:
    try:
        gpio.setup(timer_pin, gpio.OUT)
    except OSError as error:
        if error.errno != errno.EBUSY:
            raise
        print(f"GPIO{timer_pin} 배타 소유권 보호 동작 확인(EBUSY)")
    else:
        check_led(timer_pin, 0.3)
PY
}

# 두 실행 창에서 동시에 버튼이나 마이크를 잡지 않게 한다.
exec 9>"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/team8-voice-remote.lock"
if ! flock -n 9; then
    echo '다른 리모컨에서 테스트가 실행 중입니다. 먼저 그 창에서 테스트를 종료하세요.' >&2
    exit 1
fi

case ${1:-} in
    mic)
        exec "$python" -u mic_check.py
        ;;
    led)
        test_led
        ;;
    page)
        prepare_keyboard
        exec "$python" voice_remote.py --pages 30 --send-page 12
        ;;
    voice)
        prepare_gpio
        prepare_keyboard
        exec "$python" voice_remote.py --pages "${VOICE_PAGE_COUNT:-30}" --language "${2:-ko}" "${@:3}"
        ;;
    *)
        printf '%s\n' 'Usage: run-tests.sh led|page|voice|mic' >&2
        exit 2
        ;;
esac
