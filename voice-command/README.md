# Voice Command

Raspberry Pi 4B에서 버튼과 한국어 음성으로 MuPDF 슬라이드와 발표 타이머를 제어합니다. 웹 화면에서 녹음·받아쓰기·도구 판단·실행 결과를 순서대로 확인할 수 있습니다.

## 폴더 구조

| 경로 | 역할 |
|---|---|
| `main.py`, `server.py` | Python 실행 진입점, 정적 UI, JSON 제어 API와 SSE |
| `pipeline.py`, `decision.py` | 버튼·음성 처리와 Gemini Decision 요청 |
| `modules/` | GPIO, ALSA, Sherpa-ONNX, MuPDF, 타이머와 설정 |
| `tools/` | 슬라이드 이동·보기·내용 검색과 타이머 플러그인 |
| `driver/` | Pi 4용 GPIO 출력 모듈과 USB 마이크 계측 패치 |
| `ui/src/`, `ui/dist/` | React 19·Astryx 0.7.18 소스와 Pi에서 바로 서빙하는 빌드 |
| `tests/`, `download-model.sh` | 단위·HTTP 테스트와 SenseVoice 모델 다운로드 |

## Pi에서 실행

Pi의 X11 데스크톱에서 `mupdf-gl`, `xdotool`, `pdftotext`, `arecord`, `amixer`를 사용할 수 있게 준비합니다. 물리 제어에는 GPIO 칩과 `/dev/uinput`, 팀 드라이버를 사용할 권한이 필요합니다.

```bash
cd voice-command
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
bash download-model.sh
python3 main.py
```

Raspberry Pi OS Bookworm에서는 `externally-managed-environment` 오류를 피하도록 가상 환경 안에 의존성을 설치합니다. 새 터미널에서는 `source .venv/bin/activate`로 다시 활성화합니다. [Raspberry Pi OS Python 안내](https://www.raspberrypi.com/documentation/computers/os.html#use-python-on-a-raspberry-pi)

서버는 기본적으로 `http://127.0.0.1:8765`에서 시작하고 브라우저를 엽니다. 빌드된 `ui/dist/`가 포함되어 있으므로 Pi에서는 Node.js가 필요 없습니다.

1. **환경 설정**에서 Gemini API 키를 저장합니다. `GEMINI_API_KEY` 환경 변수도 사용할 수 있습니다.
2. Pi에 있는 PDF의 경로를 입력하고 **MuPDF 열기 / 연결**을 누릅니다. 다음 실행에도 같은 경로를 사용하려면 **환경 설정 저장**을 누릅니다.
3. 드라이버와 STT 모델 상태를 확인한 뒤 **리모컨 시작**을 누릅니다. 마이크 없이도 텍스트 명령과 수동 타이머 버튼으로 화면을 시연할 수 있습니다.

설정은 `~/.config/voice-command/settings.json`, 키는 같은 폴더의 `gemini.key`에 저장합니다. 키 우선순위는 환경 변수, 새 키 파일, 기존 `~/.config/voice-remote/gemini.key`입니다. 키 삭제 버튼은 새 키 파일을 삭제합니다. 환경 변수나 기존 키가 있으면 그 값이 계속 사용됩니다. 모델 기본 검색 순서는 `voice-command/model/`과 형제 폴더 `voice-remote/model/`입니다.

```bash
python3 main.py --pdf ~/Documents/slides.pdf --auto-start
python3 main.py --no-browser --port 8765
python3 main.py --headless --pdf ~/Documents/slides.pdf
python3 main.py --test-text "2분 타이머 맞추고 시작해"
```

`--headless`는 상태 이벤트를 터미널에 JSON으로 출력합니다. `--test-text`는 명령을 한 번 실행하고 Decision과 도구 결과를 JSON으로 출력합니다. `--host 0.0.0.0`으로 실행하면 같은 네트워크의 다른 기기에서 Pi IP로 접속할 수 있습니다. 별도 로그인 없이 제어할 수 있으므로 신뢰하는 네트워크에서 사용하세요.

## 파이프라인

**Input → STT → Decision → Tools**

- GPIO17 버튼을 한 번 누르면 다음 장, 두 번 누르면 이전 장을 실행합니다. 길게 누르면 ALSA로 녹음합니다. USB 드라이버가 집계한 20ms 구간 통계로 무음을 검사하고 포화를 알립니다.
- Sherpa-ONNX가 음성을 한국어로 받아씁니다. 텍스트 테스트는 받아쓰기 단계 이후부터 실행합니다.
- System 1 `gemini-decision-1`이 받은 문장에서 도구와 쪽 번호·시간 후보를 선택합니다.
- 등록된 Python 핸들러가 실행됩니다. 내용 검색 도구는 System 2 `gemini-3.5-flash-lite`로 후보를 비교합니다. 판단 중 버튼으로 페이지를 바꾸면 이전 음성 응답은 페이지를 제어하지 않습니다.
- 웹 UI는 `/api/state`에서 초기 상태를 읽고 `/api/events`에서 단계별 결과를 구독합니다.

## 새 Tool 추가하기

1. `tools/` 아래에서 `(context, request)`를 받는 함수를 작성합니다. 함수는 실행 성공 여부와 메시지를 `ToolOutcome`으로 반환합니다.
2. 같은 파일의 `TOOLS` 목록에 겹치지 않는 번호와 이름을 가진 `ToolSpec`을 등록합니다. Python 프로세스를 다시 실행하면 Decision 기준, 실행 매핑, `/api/tools` 목록에 함께 반영됩니다.

## 커널 드라이버

- `mygpio_output.c`는 `/dev/mygpio_output`을 통해 핀별 배타 소유권을 관리합니다. 녹음 상태는 GPIO18에 표시하고, 리모컨 실행 중 타이머는 기본 GPIO23의 커널 `hrtimer`로 종료 1분 전과 종료 시점에 점멸합니다.
- `usb-mic-check.patch`는 `snd-usb-audio`를 사용하는 모든 표준 USB 마이크의 캡처 장치에 `Mic Stream Stats`(9개 값)와 `Mic Energy Threshold`(1개 값)를 추가합니다. 통계 측정은 8~96 kHz의 모노 또는 스테레오 `S16_LE` PCM을 지원하며, 보정은 5초씩 측정하고 필요할 때 게인을 바꿔 다시 측정합니다.
- 커널 모듈은 Pi에서 실행 중인 커널과 버전을 맞춘 빌드가 필요합니다. 드라이버가 없는 개발 환경에서는 대시보드와 텍스트·수동 타이머 테스트를 실행할 수 있습니다.

## PC에서 빌드하고 테스트

```bash
cd voice-command/ui
npm ci
npx tsc --noEmit
npm run build
cd ../..
python -m unittest discover -s voice-command/tests -v
```

Pi에는 새로 생성한 `ui/dist/`를 소스와 함께 복사합니다. UI 개발 중에는 Python 서버를 기본 포트에 띄운 뒤 `ui/`에서 `npm run dev`로 API를 연결할 수 있습니다.
