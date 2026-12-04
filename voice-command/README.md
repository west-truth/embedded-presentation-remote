# Voice Command

Raspberry Pi 4B에서 버튼과 한국어 음성으로 MuPDF 슬라이드와 발표 타이머를 제어합니다. Meta Astryx 기반 웹 콘솔에서 녹음·VAD 크롭·받아쓰기·도구 판단·실행 결과를 실시간으로 확인할 수 있습니다.

## 폴더 구조

| 경로 | 역할 |
|---|---|
| `main.py`, `server.py` | Python 실행 진입점, 정적 UI 서빙, JSON 제어 API와 SSE |
| `pipeline.py`, `decision.py` | 버튼·음성 파이프라인과 Gemini System 1 Decision 요청 |
| `modules/` | GPIO, ALSA 커널 계측, 마이크 보정, Silero VAD, Sherpa-ONNX, MuPDF, 타이머, 설정 |
| `tools/` | 슬라이드 이동·보기·내용 검색(System 2)·타이머 플러그인 (15개 자동 등록) |
| `driver/` | Pi 4용 GPIO 출력 모듈(`mygpio_output.c`)과 범용 USB 마이크 계측 패치(`usb-mic-check.patch`) |
| `ui/src/`, `ui/dist/` | React 19·Astryx 0.7.18 소스와 Pi에서 Node.js 없이 바로 서빙하는 프리빌드 |
| `tests/`, `download-model.sh` | 단위·HTTP 테스트(90개)와 SenseVoice + Silero VAD 모델 다운로드 |

## 환경별 실행 및 테스트

프리빌드된 `ui/dist/`가 포함되어 있으므로 **실행만 할 때는 Node.js가 필요 없습니다.**

### Raspberry Pi 4B (전체 실기 실행)

Pi 데스크톱에서 `mupdf-gl`, `xdotool`, `pdftotext`, `arecord`, `amixer`를 사용할 수 있게 준비합니다. 물리 제어에는 GPIO 칩(`/dev/gpiochip0`), `/dev/uinput`, 커널 모듈(`/dev/mygpio_output`, `snd-usb-audio` 패치)이 필요합니다.

```bash
cd voice-command
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
bash download-model.sh
python3 main.py --pdf ~/Documents/slides.pdf
```

Raspberry Pi OS Bookworm에서는 `externally-managed-environment` 오류를 피하도록 가상 환경(`.venv`) 안에 의존성을 설치합니다. 새 터미널에서는 `source .venv/bin/activate`로 다시 활성화합니다.

1. **환경 설정 · 도구** 탭에서 Gemini API 키를 저장합니다(`GEMINI_API_KEY` 환경 변수도 지원).
2. PDF 경로를 입력하고 **MuPDF 열기 · 연결**을 누릅니다. 다음 실행에도 유지하려면 **환경 설정 저장**을 누릅니다.
3. **마이크 보정 · 하드웨어** 탭에서 드라이버 상태와 5초 마이크 자동 보정·LED 점검을 확인합니다.
4. 상단의 **리모컨 시작**을 누릅니다. 마이크 없이도 **실시간 콘솔**의 텍스트 명령과 수동 타이머·슬라이드 버튼으로 테스트할 수 있습니다.

### Windows (PowerShell)

Python 3.10+ 표준 라이브러리만으로 `pip install` 없이 웹 콘솔, 텍스트 명령(Gemini), 수동 타이머, 단위 테스트를 바로 실행할 수 있습니다.

```powershell
cd voice-command
$env:GEMINI_API_KEY = "YOUR_GEMINI_API_KEY"   # 또는 웹 UI [환경 설정 · 도구]에서 저장

python main.py                                # http://127.0.0.1:8765 웹 콘솔 실행
python main.py --no-browser --port 8765       # 브라우저 자동 열기 생략
python main.py --test-text "2분 타이머 맞추고 시작해"
python -m unittest discover -s tests -v       # 90개 단위 테스트 실행
```

### 일반 Linux PC / macOS

```bash
cd voice-command
export GEMINI_API_KEY="YOUR_GEMINI_API_KEY"   # 또는 웹 UI [환경 설정 · 도구]에서 저장

python3 main.py                               # 웹 콘솔 실행 (추가 패키지 불필요)
python3 main.py --test-text "12쪽 말고 15쪽으로 가줘"
python3 -m unittest discover -s tests -v      # 90개 단위 테스트 실행
```

- Linux X11 데스크톱에서는 `mupdf`, `xdotool`, `poppler-utils`를 설치하면 `--pdf /path/to/slides.pdf`로 실제 PDF 슬라이드 제어와 System 2 내용 검색까지 테스트할 수 있습니다.
- Windows/macOS/Linux PC에서 오디오 VAD·STT까지 로컬 테스트하려면 가상 환경에 `pip install sherpa-onnx==2.0.3 numpy`를 설치하고 `bash download-model.sh`로 모델을 내려받으면 됩니다.

### 설정 파일 및 실행 옵션

설정은 `~/.config/voice-command/settings.json`, 키는 같은 폴더의 `gemini.key`에 저장됩니다. 키 우선순위는 `GEMINI_API_KEY` 환경 변수 → `~/.config/voice-command/gemini.key` → 기존 `~/.config/voice-remote/gemini.key`입니다. 모델 기본 검색 순서는 `voice-command/model/`과 형제 폴더 `voice-remote/model/`입니다.

```bash
python3 main.py --pdf ~/Documents/slides.pdf --auto-start
python3 main.py --host 0.0.0.0 --no-browser --port 8765
python3 main.py --headless --pdf ~/Documents/slides.pdf
python3 main.py --test-text "2분 타이머 맞추고 시작해"
```

- `--headless`: 웹 UI 없이 상태 이벤트를 터미널에 JSON으로 출력합니다.
- `--test-text`: 텍스트 명령을 한 번 실행하고 Decision과 도구 결과를 JSON으로 출력합니다.
- `--host 0.0.0.0`: 같은 네트워크의 다른 기기에서 Pi IP로 접속할 수 있습니다(별도 로그인이 없으므로 신뢰하는 네트워크에서 사용하세요).

## 파이프라인

**Input → VAD · STT → System 1 Decision → Tool · System 2**

- GPIO17 버튼을 한 번 누르면 다음 장, 두 번 누르면 이전 장을 실행합니다. 길게 누르면 ALSA(`arecord`)로 녹음합니다.
- USB 커널 드라이버가 URB 수신 시 20ms 창마다 정수 AC 분산(`N·Σx² - (Σx)² ≥ N²·T`), 최장 연속 활성 창, 피크, 클리핑을 집계합니다.
- 유저 공간의 Silero VAD(모델 없을 시 20ms 에너지·대역 변화 폴백)가 발화 구간만 앞뒤 여백과 함께 연속 크롭한 뒤, Sherpa-ONNX(SenseVoiceSmall)로 한국어를 받아씁니다.
- System 1 `gemini-decision-1`이 문장에서 도구와 쪽 번호·시간 후보를 선택합니다.
- 등록된 Python 핸들러가 실행되며, 내용 검색(`find_slide_by_content`)은 System 2 `gemini-3.5-flash-lite`가 슬라이드 후보에서 목적지 페이지를 고릅니다. 판단 중 버튼으로 페이지나 타이머가 바뀌면 이전 음성 응답은 자동 취소됩니다.
- 웹 UI는 `/api/state`에서 초기 상태를 읽고 `/api/events`(SSE)로 단계별 결과를 구독합니다.

## 새 Tool 추가하기

1. `tools/` 아래에서 `(context, request)`를 받는 함수를 작성하고 `ToolOutcome`을 반환합니다.
2. 같은 파일의 `TOOLS` 목록에 겹치지 않는 번호와 이름의 `ToolSpec`을 등록합니다. 서버를 재시작하면 Decision 기준, 실행 매핑, `/api/tools` 목록에 자동 반영됩니다.

## 커널 드라이버

- `driver/mygpio_output.c`: `/dev/mygpio_output`을 통해 핀별 배타 소유권(`-EBUSY`)을 관리합니다. 녹음 상태는 GPIO18에 표시하고, 타이머 LED(기본 GPIO23)는 커널 `hrtimer`로 종료 1분 전(1Hz)과 종료 후 5초(4Hz) 점멸을 구동합니다.
- `driver/usb-mic-check.patch`: `snd-usb-audio`를 사용하는 모든 표준 USB 마이크 캡처 장치에 `Mic Stream Stats`(9값)와 `Mic Energy Threshold`(1값)를 등록합니다. 8~96 kHz 모노/스테레오 `S16_LE` PCM을 지원하며, 5초 자동 보정 시 배경 잡음 기준으로 커널 임계치와 ALSA 게인을 조정합니다.
- 커널 모듈은 대상 Pi 커널 버전과 일치하게 빌드해야 합니다. 드라이버가 없는 PC 환경에서도 대시보드·텍스트 명령·수동 타이머·단위 테스트를 실행할 수 있습니다.

## UI 개발 및 빌드

```bash
cd voice-command/ui
npm ci
npx tsc --noEmit
npm run build
```

UI 개발 중에는 `python main.py --no-browser`로 백엔드를 띄운 뒤 `ui/`에서 `npm run dev`로 API를 프록시 연결할 수 있습니다. 빌드 후 생성된 `ui/dist/`를 Pi에 복사하면 별도 빌드 없이 바로 서빙됩니다.
