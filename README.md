# Voice Command — 임베디드 발표 리모컨

Raspberry Pi 4B에서 **커스텀 커널 드라이버(GPIO 출력 · USB 마이크 20ms AC 통계)**, **온디바이스 음성 인식(Silero VAD + Sherpa-ONNX SenseVoiceSmall)**, **Gemini System 1/2 명령 판단**, **Meta Astryx 기반 웹 콘솔**을 결합해 발표 슬라이드(MuPDF)와 타이머를 제어하는 프로젝트입니다.

메인 프로젝트는 [`voice-command/`](./voice-command/) 폴더에 있습니다. (자세한 구조·드라이버·플러그인 설명은 [`voice-command/README.md`](./voice-command/README.md) 참고)

## 저장소 구성

| 폴더 | 설명 |
|---|---|
| `voice-command/` | **메인 프로젝트** — Python 서버·파이프라인, 커널 드라이버, 프리빌드 웹 UI(`ui/dist/`), 테스트 |
| `voice-remote/` | 이전 버전 백업 (참조용 보존) |
| `labs/` | 주차별 임베디드 실습 코드 |

## 환경별 지원 기능

| 기능 | Raspberry Pi 4B (실기) | 일반 Linux PC | Windows / macOS |
|---|:---:|:---:|:---:|
| 웹 콘솔 (`http://127.0.0.1:8765`, 라이트/다크) | O | O | O |
| 텍스트 명령 테스트 (웹 UI / `--test-text`, Gemini API) | O | O | O |
| 발표 타이머 수동 제어 & 단위 테스트 (`unittest`) | O | O | O |
| MuPDF 슬라이드 제어 · PDF 내용 검색 (`mupdf-gl`, `xdotool`, `pdftotext`) | O | O (X11) | — |
| 온디바이스 VAD · STT (`sherpa-onnx`, `numpy`) | O | O (선택 설치) | O (선택 설치) |
| 물리 GPIO 버튼·LED (`mygpio_output.ko`, `gpiod`) & USB 커널 계측 (`snd-usb-audio.ko`) | O | — | — |

> 프리빌드된 웹 UI(`voice-command/ui/dist/`)가 저장소에 포함되어 있으므로 **실행 시 Node.js가 필요 없습니다.**

---

## 환경별 실행 및 테스트 방법

먼저 저장소를 클론합니다.

```bash
git clone https://github.com/west-truth/embedded-presentation-remote.git
cd embedded-presentation-remote/voice-command
```

### 1. Windows (PowerShell) — 웹 콘솔 · 텍스트 명령 · 단위 테스트

Python 3.10 이상만 있으면 **추가 패키지 설치(`pip install`) 없이 바로** 웹 콘솔과 텍스트 명령·타이머·단위 테스트를 실행할 수 있습니다.

```powershell
# (선택) Gemini API 키 설정 — 웹 UI의 [환경 설정 · 도구] 탭에서도 저장 가능
$env:GEMINI_API_KEY = "YOUR_GEMINI_API_KEY"

# 1) 웹 콘솔 실행 (http://127.0.0.1:8765 자동 오픈)
python main.py

# 2) 브라우저 자동 열기 끄고 실행
python main.py --no-browser --port 8765

# 3) CLI에서 텍스트 명령 1회 테스트 (JSON 출력)
python main.py --test-text "발표 시간 2분 맞추고 바로 시작해 줘"

# 4) 전체 단위 테스트 실행 (90개)
python -m unittest discover -s tests -v
```

### 2. 일반 Linux PC (Ubuntu / Debian 등)

```bash
# (선택) Gemini API 키 설정 — 웹 UI의 [환경 설정 · 도구] 탭에서도 저장 가능
export GEMINI_API_KEY="YOUR_GEMINI_API_KEY"

# 1) 추가 패키지 없이 웹 콘솔 바로 실행
python3 main.py

# 2) 텍스트 명령 1회 테스트
python3 main.py --test-text "12쪽 말고 15쪽으로 가줘"

# 3) 단위 테스트 실행
python3 -m unittest discover -s tests -v
```

X11 데스크톱에서 실제 PDF(MuPDF) 제어 및 내용 검색(System 2)까지 테스트하려면 아래 패키지를 설치한 뒤 `--pdf` 옵션을 넘깁니다.

```bash
sudo apt install -y mupdf xdotool poppler-utils
python3 main.py --pdf /path/to/slides.pdf
```

### 3. macOS

Windows와 동일하게 Python 3 표준 라이브러리만으로 웹 콘솔, 텍스트 명령, 수동 타이머, 단위 테스트를 바로 실행할 수 있습니다.

```bash
export GEMINI_API_KEY="YOUR_GEMINI_API_KEY"
python3 main.py
python3 -m unittest discover -s tests -v
```

### 4. Raspberry Pi 4B (전체 하드웨어 실기 실행)

Raspberry Pi OS Bookworm(64-bit) 기준입니다.

```bash
# 1) 시스템 도구 준비
sudo apt update
sudo apt install -y mupdf xdotool poppler-utils alsa-utils python3-venv

# 2) 가상 환경 생성 및 의존성 설치
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3) 온디바이스 모델 다운로드 (SenseVoiceSmall 한국어 STT + Silero VAD, SHA-256 검증)
bash download-model.sh

# 4) 커널 드라이버 확인 (mygpio_output, snd-usb-audio 패치 모듈 로드 후)
ls -l /dev/mygpio_output /dev/uinput
amixer controls  # USB 마이크에 'Mic Stream Stats', 'Mic Energy Threshold' 표시 확인

# 5) 실행
python3 main.py --pdf ~/Documents/W10_Device_Driver.pdf
```

같은 네트워크의 노트북/태블릿에서 Pi 웹 콘솔에 접속하려면 `--host 0.0.0.0`을 추가합니다 (`http://<Pi_IP>:8765`).

```bash
python3 main.py --host 0.0.0.0 --no-browser --pdf ~/Documents/W10_Device_Driver.pdf
```

---

## 주요 실행 옵션 (`main.py`)

```bash
python3 main.py --pdf ~/Documents/slides.pdf --auto-start   # 서버 시작과 동시에 리모컨 자동 시작
python3 main.py --host 0.0.0.0 --port 8765 --no-browser     # 외부 기기 접속 허용 + 브라우저 미실행
python3 main.py --headless --pdf ~/Documents/slides.pdf     # 웹 UI 없이 터미널 JSON 로그로 실행
python3 main.py --test-text "타이머 3분 맞춰 줘"             # 단발 텍스트 명령 테스트 후 종료
```

## 웹 UI 수정 및 재빌드 (개발자용)

UI 소스(`voice-command/ui/src/`)를 수정할 때만 Node.js 20+가 필요합니다.

```bash
cd voice-command/ui
npm ci
npx tsc --noEmit
npm run build
```

빌드 결과물(`voice-command/ui/dist/`)을 갱신하면 Python 서버가 그대로 서빙합니다.
