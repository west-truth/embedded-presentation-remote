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
import time
import mygpio as gpio

gpio.setup(18, gpio.OUT)
try:
    gpio.output(18, gpio.HIGH)
    on = gpio.read_output(18)
    time.sleep(2)
    gpio.output(18, gpio.LOW)
    off = gpio.read_output(18)
finally:
    try:
        gpio.output(18, gpio.LOW)
    finally:
        gpio.cleanup()

if (on, off) != (1, 0):
    raise SystemExit(f"핀 읽기값이 예상과 다릅니다. ON {on}, OFF {off}")
print(f"핀 읽기값 ON {on}, OFF {off}. 실제 LED도 켜졌다 꺼졌는지 확인하세요.")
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
