# 임베디드시스템 팀 프로젝트 인수인계

## 2026년 12월 1일 기준 현황

> **12월 1일 기말 고도화 로컬 구현 완료 (Pi 보드 적재·실기 검증 대기)**
> - **단일 버튼 3단 제스처 (`GPIO17`)**: [mygpio.py](voice-remote/mygpio.py) `open_event_queue()`로 커널 에지 방향·`timestamp_ns`·순번을 보존하고, [gesture.py](voice-remote/gesture.py)가 **단일 클릭(`NEXT`) · 더블클릭(`PREVIOUS`) · 길게 누르기(`PTT` 음성 녹음)**를 분리한다. 비동기 음성 워커 대기 중에도 버튼 이동이 즉시 실행되며 이동 순번(`nav_seq`)으로 뒤늦은 음성 페이지 역전을 막는다.
> - **USB 오디오 실시간 20ms 계측 본편 직결 (`snd-usb-audio.ko`)**: [usb-mic-check.patch](voice-remote/driver/usb-mic-check.patch)에 `Mic Stream Stats`(8-int: `capture_seq`, `stream_frames`, `total_windows`, `active_windows`, `clip_windows`, `stream_peak`, `stream_clipped`, `stream_rate`)와 `Mic Energy Threshold`(기본 `9664`, `mic_check.py` 보정 연동)를 추가했고 [alsa_meter.py](voice-remote/alsa_meter.py)가 `amixer`로 읽어 녹색 LED(`GPIO18`) 점등·무음 차단·클리핑 경고를 결정한다(기존 `Mic Check Stats` 하위 호환 유지).
> - **2핀 배타 소유권 및 커널 `hrtimer` 마감 예약 (`mygpio_output.ko`)**: [mygpio_output.c](voice-remote/driver/mygpio_output.c)에 핀별 배타 소유권(`-EBUSY`), 정수 인자 `SET_TIMER_MS`(남은 시간 ms 기반 마감 1분 전 2Hz·종료 8Hz 5초 `hrtimer`), 문자열 `.read()`(`GPLEV0` 레벨·모드 반환, 1바이트 읽기는 `'0'`/`'1'` 호환)를 구현하고 타이머 소유 창([control.py](voice-remote/desktop/control.py))이 여분 적색 LED(`GPIO23`, 물리 16번 핀)를 단독 구동하도록 분리했다.
> - **로컬 빌드·검증 완료**: ARM64 크로스컴파일 산출물 `cross-compile/output/voice-remote/{mygpio_output.ko,snd-usb-audio.ko}` (`vermagic=6.18.64-v8-uvc` 및 심볼 CRC 일치 확인), 단위·통합 회귀 테스트 Windows 65개(Unix 소켓 3개 제외)·WSL 68개 및 `text-jev` 4개 전원 통과.

Raspberry Pi 4B에서 **GPIO 버튼을 누르고 말하면 PDF와 발표 타이머를 조작**하는 프로젝트다.
발표 화면은 Pi의 MuPDF에 띄운다. Gemini와 Jev는 Pi가 외부 API에 직접 연결하고, 번호·방향·제목
기반 로컬 시연도 가능하다. 기록된 음성 실험은 대부분 합성 WAV를 사용했다. 실제 발표장에서
발표자가 버튼을 누르고 말했을 때의 명령 성공률과 화면 전환까지의 지연은 별도로 확인할 항목이다.

[과제 조건과 강의 원본](#과제-조건을-확인할-원본) · [수업 코드와 팀 코드 비교](#수업-코드에서-실제로-달라진-부분) · [팀 타이머 오버레이 자료](#11월-29일--팀-타이머-오버레이-통합)

### 어디서 무엇을 실행할지

| 대상 | 위치와 용도 |
|---|---|
| 작업 소스 | 이 저장소의 `voice-remote/`. 루트에서 Git으로 관리하는 공개 [GitHub main](https://github.com/west-truth/embedded-presentation-remote/tree/main)의 코드 기준은 `070294d`다. |
| **Jev Voice Test** | Pi 바탕화면의 `team8-jev-tools.desktop`. `~/.cache/text-jev-codex-20261128/voice-remote/desktop/control.py`를 연다. **Jev, STT 기반 Gemini Decisions, 두 원음 모드, 공유 타이머와 알림, 마이크 보정, 수동 PDF 조작을 함께 시험할 때 이 창을 사용한다.** 바로가기의 기본 모드는 `jev-tools-ko`다. |
| **Voice Remote Test** | Pi의 `~/Project/voice-remote/`에서 실행되는 이전 테스트 창. 기존 페이지 전용 Gemini·Jev와 API 키 설정을 제공한다. 이 경로의 `--natural gemini`는 **받아쓰기 기반 페이지 판단**을 뜻한다. |
| **Voice Remote Local** | 같은 Pi `~/Project/voice-remote/`의 로컬 전용 창. **시연 · 영어 번호 / next / previous** 및 **한국어 · 제목과 별칭**을 시험할 때 쓴다. |

두 Pi 실행본의 CLI 옵션과 API 키 설정 코드 존재 여부를 12월 1일에 확인했다. 최신 테스트 본은
기존 프로젝트의 `.venv`와 `model`을 공유한다. 모델 경로나 팀원의 GPIO 변경을 추적할 때는
저장소, Pi 기존 프로젝트, Pi 최신 테스트 본을 각각 확인한다. 예전 실험용 캐시 폴더도 여러 개 있다.

Pi 데스크톱 터미널에서 최신 창을 Gemini Decisions 모드로 바로 열려면 기존 테스트 창을 닫고 실행한다.

```bash
cd ~/.cache/text-jev-codex-20261128/voice-remote
GDK_BACKEND=x11 VOICE_REMOTE_MODE=gemini-decisions-tools-ko /usr/bin/python3 desktop/control.py
```

1. 최신 테스트 창을 열고 음성 모드와 발표 PDF를 선택한다. 보드의 기본 자료는
   `~/Documents/W10_Device_Driver.pdf`이며 33쪽이다.
2. **음성 테스트 시작**을 누르고 MuPDF 창을 선택한다. **Ready**가 뜬 뒤 물리 버튼을 누르고
   LED가 켜지면 말한 다음 뗀다. CLI와 GTK 창 사이의 실행 진입점은 `desktop/run-tests.sh`다.
   이 스크립트는 GPIO·가상 키보드 장치 권한을 확인하고 잠금 파일로 중복 하드웨어 테스트를 막는다.
3. 음성을 시험하기 전 **LED 2초 켜기**, **12쪽 이동 테스트**, **마이크 보정**으로 경로를 확인할 수 있다.
   PDF 제어와 타이머에는 별도 화면 버튼이 있어 모델 응답과 실제 장치 동작을 따로 확인할 수 있다.

Pi 연결 정보와 빌드 경로는 아래의 과제·장치 기록과 [실행 안내](voice-remote/README.md)에 있다.
현재 실행 방식은 Linux의 GPIO, ALSA, `/dev/uinput` 및 MuPDF의 X11 창 제어를 사용한다.
Windows의 WSL2에서는 GTK 의존성을 준비하면 설정 GUI와 화면 타이머를 시험할 수 있다. 물리 버튼
녹음 경로를 WSL에서 재현하려면 별도 입력과 마이크 연결이 필요하다.

### 현재 음성 모드와 PDF 검색

| 최신 테스트 본의 옵션 | 1차 입력과 판단 | 지원하는 동작 |
|---|---|---|
| `--natural jev-tools` | Pi의 SenseVoiceSmall 한국어 STT(ITN 켜짐) → OpenRouter Jev | PDF·타이머 도구, 내용 검색 시 Gemini Flash-Lite 추가 호출 |
| `--natural gemini-decisions-tools` | 같은 Pi STT와 같은 도구·인자 질문 → Google Gemini Decisions | Jev 모드와 같은 동작 및 검색 경로. 1차 백엔드만 교체한 비교 모드 |
| `--natural gemini` | 원음 WAV → Gemini Decisions | PDF·타이머 도구. 특정 쪽 찾기와 시간 설정은 도구 전용 문맥으로 2차 Decisions 호출 |
| `--natural flash-lite` | 원음 WAV → Gemini 3.5 Flash-Lite | 번호·첫/이전/다음/마지막 쪽, 전체화면 전환, 확대·축소, 타이머 |
| `--natural gemini-text`, `--natural jev` | 받아쓴 문장 → 이전 Gemini 페이지 탐색 또는 Jev 페이지 선택 | 페이지 중심의 별도 CLI 경로 |
| `--slide-commands`, `--digits`, `--local` | Pi에서 Vosk 또는 SenseVoice와 로컬 로직 사용 | 영어 번호·방향·숫자, 한국어 제목·별칭 |

- STT 도구 모드 두 개는 [text_decisions.py](voice-remote/text_decisions.py)를 공유한다. 최초 요청은
  **받아쓴 문장, 전체 쪽수와 현재 쪽, 문장에서 뽑은 페이지·시간 후보, 도구 선택지**다. 번호나
  시간이 있는 명령은 도구 선택과 후보 선택을 같은 요청에 묻는다. 띄어쓰기와 동사 오인식을
  고려한 지시문을 쓰지만, STT가 숫자·단위·부정어를 잃으면 후보 생성이나 최종 판단이 실패할 수 있다.
  원음 Gemini의 기본 신뢰도 기준 0.8은 별도 설정이다.
- Flash-Lite 원음의 `heard`는 모델이 발음과 발표 맥락을 참고해 **이해한 말을 짧게 정리한 값**이다.
  실행 로그에서 해석과 동작을 함께 확인할 수 있다. 관련 지시문과 응답 형식은
  [flash_audio.py](voice-remote/flash_audio.py)에 있다.
- **내용 찾기**를 고른 경우에 Flash-Lite를 호출한다. 실제 음성 시험에서는 **같은 원음과 쪽 후보**를
  보내고, 텍스트 점검용 `--parse`에서는 문장을 보낸다. 발표 PDF를 열 때 `pdftotext`로 쪽별
  텍스트를 추출해 [slide_search.py](voice-remote/slide_search.py)에서 색인한다. PDF 옆의
  `발표.pdf.commands.txt` 별칭도 쪽별 텍스트 앞에 넣는다.
- PDF가 **60쪽 이하이고 목차 JSON이 6,000자 이하**면 쪽마다 처음 세 줄을 합친 최대 140자의
  짧은 목차를 보낸다. 큰 자료는 로컬에서 한영 단어·한국어 두 글자 조합으로 후보 **최대 5쪽**을
  먼저 고른다. 이 경로는 STT와 후보 회수율의 영향을 받는다. 스캔 PDF나 설명이 없는 그림은
  추출 텍스트가 부족하므로 별칭을 추가하는 편이 낫다. 원음 Decisions 단독 모드의 쪽 찾기는
  별도 구현이며 최대 254쪽을 한 번의 선택지로 다룬다.
- 모델 비교는 먼저 짧은 명령, 번호, 시간 설정, 내용 검색을 분리한다. `last-voice.log`에서
  받아쓰기 결과와 API 단계·실행 여부를 확인한다. 버튼을 뗀 뒤 표시되는 시간에는 녹음 마무리와
  실행 경로가 포함된다. 저장 WAV만 사용한 실험 시간과 직접 합산하지 않는다. 사용자가 과거에
  제시한 1초 중단 기준은 해제됐다. 추가 시험은 실제 발표자 음성과 핵심 사례 위주로 진행한다.

### 타이머, 보정, 로그

- **공유 타이머.** 최신 테스트 창이 [PresentationTimer](voice-remote/timer_controller.py)를 소유하고,
  음성 자식 프로세스는 `VOICE_TIMER_SOCKET`으로 동일 상태를 조작한다. 설정만, 설정 후 시작,
  시작·재개, 일시정지, 남은 시간, 초기화를 화면과 음성에서 쓸 수 있다. 지원 시간은 1초~120분이다.
  3·2·1분 전과 종료를 기록하고, 녹음 LED가 마지막 1분 및 종료 점멸보다 우선한다. 음성 테스트만
  종료해도 창의 타이머는 계속 간다. 창을 닫으면 그 창의 타이머가 종료된다.
- **타이머 오버레이.** 설정, 설정 후 시작, 시작·재개, 일시정지, 남은 시간 조회, 초기화가 처리된
  직후와 3·2·1분 알림, 종료, 미사용 자동 초기화 때 화면 오른쪽 위에 알림이 4초간 표시된다.
  표시 중 새 알림이 오면 내용이 바뀌고 그 시점부터 4초를 센다. 세부 경로와 Pi에서 확인한
  동작은 [팀 오버레이 통합 기록](#11월-29일--팀-타이머-오버레이-통합)을 참조한다.
- **커널의 입력 측정.** 팀 [USB 오디오 패치](voice-remote/driver/usb-mic-check.patch)는
  `08bb:2902` PCM2902의 16비트 모노 캡처에서 첫 5초의 최대 크기, 최대·최소값에 닿은 표본 수,
  전체 표본 수를 USB 패킷에서 센다. ALSA의 `Mic Check Stats`로 읽는다. 12월 1일에 보드에서
  이 USB ID와 `Mic Check Stats`, `Mic Capture Volume`을 확인했다. 다른 USB 마이크로 교체할 때는
  먼저 장치 ID와 ALSA 항목의 존재 여부를 확인한다.
- **사용자 공간의 보정.** [mic_check.py](voice-remote/mic_check.py)가 48kHz로 5초씩 최대 세 번
  녹음한다. 초반 1초의 배경 소음과 이후 말한 구간을 분리하고, 큰 말소리를 `-9~-3 dBFS`
  (디지털 한계가 `0 dBFS`)에 맞추도록 입력 게인을 조절한다. 큰 순간 소리에 필요한 여유를
  보고 증폭을 제한한다. 조절 후 목표에 들지 않거나 취소하면 시작 게인을 복원하고 읽어서 확인한다.
  강의실에서 같은 사람이 같은 거리로 말했을 때의 보정 전후 음질·명령 성공률 비교가 남아 있다.
- **로그.** Pi의 `~/.cache/voice-remote/test-session.log`는 화면 상태와 테스트 진행 기록이고
  `~/.cache/voice-remote/last-voice.log`는 `STT result`, `ToolResult`, `ToolError` 등을 담는다.
  보정이 갑자기 끝나면 마지막 한 줄보다 직전 측정값, 시험 게인, 복원 메시지를 같이 확인한다.

현재 Pi의 커널은 `6.18.64-v8-uvc`다. 팀 USB 오디오 모듈은 실행 커널의 `updates/`에,
GPIO 출력 모듈은 `extra/`에 있다. GPIO 출력 장치와 `/dev/uinput` 설정은
[실행 안내](voice-remote/README.md)를 따른다. 오디오 장치와 커널 통계를 읽는 점검 명령은 다음과 같다.

```bash
lsusb
amixer -c Device cget "iface=PCM,name=Mic Check Stats,device=0"
amixer -c Headphones sget PCM
```

변경 후 기본 회귀 검사는 저장소 루트에서 실행한다.

```bash
python -m unittest discover -s voice-remote/tests -q
python -m unittest discover -s experiments/text-jev -p test_text_decisions.py -q
```

12월 1일 Windows 검사에서는 본편 28개 중 26개 통과·Unix 전용 2개 건너뜀, STT 도구
실험 검사 4개 통과였다. Unix 소켓을 쓰는 공유 타이머 검사 2개는 WSL에서 따로 통과했다.
위 검사는 오프라인 로직을 확인한다. 실제 버튼·USB 녹음·HDMI 장치는 Pi에서 시연 경로로 확인한다.

### Git과 API 키

- 소스의 기준은 메인 PC에서 관리하는 Git `main`과 공개 GitHub 저장소다. Pi는 실행 환경이다.
  `1b5951d`에서 PC의 Kev/Gemma 분류 서비스·SSH 역방향 터널·관련 모드를 제거했다.
  구동에 쓰이는 네트워크 연결은 선택한 클라우드 API 모드에 해당한다.
- 두 Pi 테스트 창의 **API 키 설정**을 열어 Gemini와 OpenRouter 키를 따로 저장한다.
  Pi 계정의 `~/.config/voice-remote/gemini.key`, `openrouter.key`에 권한 `0600`으로 저장하며,
  기존 키는 가린 입력란에 표시한다. 빈칸으로 해당 키 파일을 지울 수 있다. GUI에서 저장한 키는
  다음 음성 테스트 시작부터 읽는다. Jev로 도구를 고르고 내용 검색까지 사용할 경우 두 키가 필요하다.
- 키 파일은 저장소 밖에 두며 `*.key`, `.env`, 로컬 OpenRouter 키 텍스트는 Git에서 제외한다.
  12월 1일에 공개 `main`의 기록을 Pi에 설치된 실제 Gemini·OpenRouter 키와 대조해 일치 항목이
  없음을 확인했다. 키는 Pi에서 읽고 검사에는 Git 객체만 전달했다. 설정 UI 구현은 `839745f`다.

### 과제 발표에서 강조할 것과 검토 중인 확장

과제 원본 W11 32쪽은 **수업의 `mygpio.py`를 사용한 자체 앱**을 요구하고, 직접 작성한
`file_operations` 또는 기존 Linux 서브시스템 활용을 가점 대상으로 명시한다. 외부 장비는
웹캠 등 저가 주변기기를 쓸 수 있고 평가 비중은 교수 80%, 동료 20%다. 사용자에게서 전달받은
교수 피드백은 해당 처리를 커널이나 드라이버에서 맡는 이유를 설명할 수 있어야 한다는 것이다.
[W11 과제 원본 PDF](<../../Downloads/임베디드시스템_라즈베리파이/W11_Device_Driver2.pdf>)

현재 바로 설명할 팀 커널 코드는 GPIO 문자 드라이버의 `.read()`와 USB 오디오 패치다.
`.read()`는 **BCM2711의 GPLEV0**를 읽으며, 녹음 LED를 켠 직후 애플리케이션 로그에서
사용한다. USB 오디오 패치는 **사용자 공간에서 리샘플링하기 전** USB 표본의 클리핑을 센다.
버튼은 `gpiod`, 녹음·믹서는 ALSA, MuPDF 키 입력은 `uinput`을 이용한다.
라이브 시연에서는 물리 버튼과 LED의 실제 동작을 먼저 보여주고, 원본 USB 입력 통계와 보정 전후
차이를 함께 보여줄 수 있다. 사용자의 최근 방향에 맞춰 G10S 전용 HID 검토는 종료했다.
아래는 Pi의 GPIO와 출력 장치를 중심으로 검토하고 있는 확장이다.

| 확장 후보 | 실제로 연결할 부분과 확인 기준 |
|---|---|
| **ALSA 재생 볼륨·음소거** | 우선 검토안. GPIO 버튼 또는 음성 요청 → `libasound`/ALSA 믹서 → Pi 3.5mm 출력 → 상태를 다시 읽어 UI·LED에 표시. Pi `Headphones` 카드에서 `PCM` 재생 볼륨 및 스위치를 읽었다. 기존 마이크 보정은 별도의 USB **입력** 경로다. 스피커/이어폰을 연결해 출력 변화와 직전 상태 복귀를 확인해야 한다. [ALSA 믹서 API](https://www.alsa-project.org/alsa-doc/alsa-lib/group___simple_mixer.html) |
| **HDMI 모니터 밝기** | HDMI의 DDC/CI를 쓰는 실제 밝기 제어. Pi에서 `/dev/i2c-20`, `/dev/i2c-21`을 확인했다. 확인 당시 HDMI 두 포트가 미연결 상태였으므로, 발표용 모니터가 연결되면 `ddcutil getvcp 10`으로 읽기 지원부터 확인한다. 모니터에서 밝기 조절과 재조회까지 시연할 수 있을 때 채택한다. [Linux I²C 인터페이스](https://docs.kernel.org/6.14/i2c/dev-interface.html) · [DDC/CI 밝기 제어](https://www.ddcutil.com/command_setvcp/) |
| **실물 자료 카메라** | Opus와 과제 기준으로 비교한 대안. GPIO 이벤트로 **PDF 회로도 → USB 웹캠으로 실물 보드 → 프레임 고정 → 같은 PDF 쪽으로 복귀**. V4L2 버퍼에서 실제 프레임을 받아 표시하며 Pi 커널에 `uvcvideo`가 설치돼 있다. 웹캠과 화각이 확보되면 검토한다. 수업 제공 UVC 밝기 패치는 출처를 별도로 표시한다. [V4L2 버퍼 스트리밍](https://docs.kernel.org/userspace-api/media/v4l/mmap.html) |

다음 작업은 실제 연결한 재생 장치에서 ALSA 제어를 확인하고 필요하면 기존 화면/음성에 연결하는
것이다. 버튼을 추가한다면 기존 녹음 버튼 및 LED와 동작이 충돌하는지 확인한다. 이미 구현한
모드와 실험 단계 기능을 섞지 않도록 시연 기록에는 실행본, 장치, 입력 방식, 성공 기준을 남긴다.

## 이전 구현 및 실험 기록

### 11월 29일 — 팀 타이머 오버레이 통합

팀이 공유한 [11월 29일 수정.zip](<../../.paseo/uploads/upload_bb5281dd-084b-4601-8d69-439686f38734/11월 29일 수정.zip>)에는 Pi용 Python 파일 네 개, 변경 설명, Gemini 원음 명령
시험 결과, 별도 웹 테스트 앱 ZIP이 있다. Pi에서 쓰는 최신 테스트 경로에 오버레이 동작을 통합한
커밋은 [ca68d03](https://github.com/west-truth/embedded-presentation-remote/commit/ca68d038aae2ae6c225a2f3ebccda9cce683589d)이다.

- **테스트 창.** 팀의 Tk 방식은 기존 테스트 창과 같은 GTK/GLib로 옮겼다.
  화면 버튼은 타이머의 적용 결과를 바로 표시한다. 음성 실행은
  [timer_bridge.py](voice-remote/timer_bridge.py)가 성공한 `apply`의 결과를 GTK 메인 루프로
  넘긴다. 이 경로를 쓰는 Jev, STT Gemini Decisions, 원음 Decisions와 원음 Flash-Lite가 모두
  같은 [VoiceTools 실행기](voice-remote/voice_tools.py)를 사용한다. 단순 상태 갱신은 타이머
  숫자만 고치며, 마일스톤·종료·자동 초기화는 타이머를 소유한 창에서 한 번씩 표시한다.
- **직접 CLI 실행.** X11 디스플레이가 있는 Pi에서 도구 모드를 직접 실행하면
  [timer_overlay.py](voice-remote/timer_overlay.py)의 GTK 표시 프로세스에 알림을 보낸다.
  타이머 조작은 `VoiceTools.execute()`, 자연 발생 이벤트는
  [StatusIndicator](voice-remote/status_indicator.py)에서 전달한다. 앱을 종료하면 GTK 창이나
  CLI의 표시 프로세스도 정리한다.
- **검토 후 수정.** 긴 자동 초기화 알림에서 짧은 초기화 알림으로 연달아 바뀔 때 GTK가 이전
  너비를 유지해 창 오른쪽이 화면 밖으로 나갔다. 새 글자의 크기로 창을 다시 맞춘 뒤 위치를
  잡도록 수정했다. Pi의 실제 전체화면 MuPDF에서 버튼 조작, 음성 명령 실행 경로를 모의 호출한
  조작·조회, 3·2·1분과 종료·자동 초기화를 확인했다. 메시지 길이가 바뀌어도 화면 오른쪽 여백이
  20픽셀이었고 PDF 포커스가 유지됐다. 4초 자동 숨김과 새 알림에 의한 시간 연장도 확인했다.
  크기 수정은 [070294d](https://github.com/west-truth/embedded-presentation-remote/commit/070294d7a2d4591c3608f9886bdb8cc63c053a78)이며
  Pi의 **Jev Voice Test** 실행 파일에도 반영됐다.

팀 ZIP의 Tk 미리보기에는 닫기 버튼과 진행 막대가 있고, Python LED 실험에는 3·2분 시점의
추가 짧은 점멸이 있다. 현재 통합본의 팝업은 자동으로 숨고, LED는 기존 녹음·마지막 1분·종료
패턴을 사용한다. `SET_BLINK` ioctl과 커널 타이머는 팀 설명에 적힌 설계 후보다.

팀의 11월 29일 Gemini 원음 시험 메모에는 `타이머 멈춰줘` 8/12, `타이머 일시정지` 7/12,
`타이머 켜줘` 7/8, `타이머 시작` 7/8, `타이머 시작해줘` 8/9가 기록돼 있다. 원음의 분·초
동시 인식과 시작 명령 지연을 비교한 기록이다. 시도당 4.5초(주제 검색 7초) 설정은 ZIP 안의
웹 앱 `server.ts`에 있다. Pi의 Python `DecisionsClient` 기본 제한은 5초다. 위 Pi 검토에서는
판단 결과가 타이머까지 전달되는 경로와 오버레이를 시험했으며, 팀의 모델 성공률은 별도 실험 기록으로
본다.

### 11월 28일 — 기능 테스트 화면과 공유 타이머

테스트 화면에서 음성 없이도 처음/이전/다음/마지막/번호 이동, 전체화면, 확대·축소,
타이머 설정/설정 후 시작/시작·재개/일시정지/조회/초기화를 직접 실행할 수 있게 했다.
마이크 보정과 LED 직접 테스트도 같은 화면에 있다.

타이머 소유자는 테스트 창이며, 음성 자식 프로세스는 `VOICE_TIMER_SOCKET`으로 같은
타이머를 조작한다(`timer_bridge.py`). 음성 테스트 종료가 타이머 초기화로 이어지지 않는다.
직접 CLI 실행에서는 기존 프로세스 내부 타이머를 계속 쓴다. 타이머 표시와 이벤트 로그는
테스트 창이 한 번만 출력한다. ‘설정만’과 ‘설정 후 시작’을 화면과 실행 로그에서 구분한다.
사용자용 실행 로그는 Pi `~/.cache/voice-remote/test-session.log`, 음성 상세 응답은
`last-voice.log`에 기록한다. 파일들은 로컬 Pi 진단용이며 저장소에 추가하지 않는다.

Pi의 실제 UI 버튼으로 30초 시작→29초 일시정지→음성 경로의 공유 클라이언트 재개→초기화를
확인했고, 직접 ‘다음’ 버튼으로 선택한 33쪽 PDF가 1쪽에서 2쪽으로 이동하는 것을 확인했다.
타이머 공유 통신 검사도 Pi에서 통과했다. 해당 실행본의 현재 위치는 위 표에 적었다.

### 11월 28일 — 타이머 통합 수정 및 Git 관리 시작

사용자가 요청한 Git 관리 위치는 **메인 PC의 이 프로젝트 루트**다. 로컬 `main` 브랜치를
만들고 기존 소스·실험 기록을 기준 커밋 `87719cb`로 저장했다. 이후 공개 GitHub 원격을 연결했다.
API 키 파일, 모델, 녹음 WAV, 가상환경, 빌드 산출물과 기존 전체 백업은
`.gitignore`로 제외한다. 강의 자료와 발표자료 폴더도 현재 추적 범위에서 제외했다.
앞으로 메인 PC에서 수정·커밋하고 필요한 파일을 Pi에 반영한다.

Pi의 팀원 `timer_controller.py`는 이전 첨부 원본에 `wake()`만 추가한 버전이었다.
사용자 승인으로 메인 PC의 수정된 타이머와 팀원 공개 호출 방식을 하나의 파일로 통합했다.

- 시작 시간보다 긴 마일스톤 알림은 생략한다. 30초 시작 시 3·2·1분 알림이 몰리지 않는다.
- 종료 후 유휴 시간은 종료 시각, 일시정지 후 유휴 시간은 정지 시각부터 계산한다.
- `start_or_resume()`는 반복 호출해도 계속 실행한다. 버튼 토글이 필요하면 `toggle()`을 쓴다.
- 팀원 호출 `set_duration`, `pause`, `reset`, `remaining_seconds`, `format_remaining`,
  `format_status_message`, `touch_activity`, `wake`, `wait_for_event`를 지원한다.
- 음성 실행기용 `apply`, `snapshot`, `poll_events`, `wait`도 같은 상태를 사용한다.
  `wait_for_event`의 마일스톤 이름은 기존 `MILESTONE_3M` 형식을 유지한다.
- 유효한 시간은 본편 기준인 1초~120분이며 설정 메시지에서 존재하지 않는 ‘버튼 2’ 안내를 제거했다.

동일한 파일을 Pi의 `~/Project/voice-remote/timer_controller.py`와 별도 Jev 실행본의
`~/.cache/text-jev-codex-20261128/voice-remote/timer_controller.py`에 반영했다.
변경 전 두 파일은 Pi `~/.cache/timer-backup-20261128-140713/`에 보관했다.
메인 PC의 기존 검사 및 재현 검사 통과, Pi 구문 검사와 업로드 파일 일치 확인을 완료했다.
실행 중인 앱은 재시작하지 않았다. Pi의 `mygpio.py`는 이번 수정 대상이 아니다.

### 11월 28일 — STT + Jev 단일 요청 도구 초기 구현

사용자가 `experiments/text-jev/PLAN-codex.md` 구현을 승인했다. 과도한 검증·방어장치보다
핵심 명령의 실제 성공률과 속도를 우선하며 초기 구현에서는 기본 도구부터 다뤘다.
`voice-remote/text_candidates.py`와 `text_decisions.py`가 실제 ITN STT 문장에서 숫자/시간
후보를 구성하고 Jev 한 요청으로 동작·필요한 후보를 선택한다. 기존 `VoiceTools.execute()`를
재사용하며 새 선택 모드는 `--natural jev-tools`, 데스크톱 목록은 `Jev · 한국어 발표 도구`다.
초기 구현은 전체화면·확대·축소·번호 이동·타이머를 지원했다. 이후 내용 찾기와 Gemini Decisions
비교 버전이 추가됐으며 최신 경로는 위 음성 모드 설명을 따른다.

실제 Pi 합성 WAV 50개 첫 실행 36/50, STT+판단 중앙값 1.12초(API 0.36초).
띄어진 숫자/단위와 설명·이동 구분을 수정한 뒤 실패 14개만 재시험해 12개를 해결했다.
추가 텍스트 6개(첫/마지막·전체화면·확대·축소·내용 검색 제외)도 맞았다.
최종 버전 전체를 독립 재시험한 48/50 결과로 표현하면 안 된다.
남은 두 건은 `여려섯`으로 깨진 번호와 STT가 부정을 잃은 `설정 하마`다.
외부 API 총 70회. 필요한 오프라인 검사 3개와 CLI 로딩을 확인했다.

Pi 별도 실행본은 `~/.cache/text-jev-codex-20261128/voice-remote`다. 당시에는
`~/Project/voice-remote`의 실행 파일을 바꾸지 않고 venv와 모델을 재사용했다.
이 음성 비교에서는 키보드/PDF를 모의 실행했다.
실행법과 건별 결과는 [text-jev README](experiments/text-jev/README.md)를 따른다.

### 11월 28일 — STT 경유 비교

사용자가 “STT로 하면?”이라고 요청하여 같은 6개 WAV로 **실제 Pi SenseVoiceSmall 출력 → 같은
두 단계 Decisions**를 비교했다. 정답 문장을 대신 넣거나 숫자를 임의로 보정하지 않았다.
STT 모델 로딩 시간, 건별 STT 시간, API 단계 시간, 전체 시간과 실제 인식문을 각각 남겼다.
이 요청은 STT 경유 방식의 시험이며 현재 본편 기본 경로를 자동으로 바꾸라는 요청은 아니다.
1초 중단 기준은 계속 해제된 상태다.

Pi의 기존 SenseVoiceSmall 한국어(sherpa-onnx 2.0.3, CPU 4스레드)로 6개를 받아쓴 결과,
STT→Decisions 동작·인자 정답은 4/6으로 원음 직접 입력 4/6과 같았다. 기본 신뢰도 0.8을
재현하면 STT 4/6, 원음 3/6이다. STT는 중앙값 0.859초, STT+판단+시험 객체 실행은
1.724초(범위 1.340~2.074초), 기존 원음 경로는 0.952초였다. 초기 모델 로딩 9.670초,
인위적 API 간격 대기·녹음·실제 화면 갱신은 건별 지연에 포함하지 않는다.

내용 찾기 “인식 실험 결과 있는 쪽 보여 줘”는 실제 STT 문장으로 22쪽을 맞혔다.
12쪽 요청은 “열2번째 슬라이드를 외워줄 수 있나요”로 받아써져 1차 `none`이 됐다.
타이머는 “이 분 으로 맞 추고 바로 시작 해”를 받아썼고 2차에서 `set_start_timer`, `minutes=2`까지
골랐지만 `seconds=unknown`이라 실행을 거절했다. 이는 STT의 손실과 Decisions 인자 해석 실패를
구분해야 하는 사례다. 한국어 합성 음성의 소수 개발 사례이며 사람의 마이크 정확도 시험이 아니다.
[STT 건별 결과](experiments/audio-command/results/tool-stt-full-smoke.jsonl)

재현: `tool_smoke.py --phase full --input-mode stt --model-dir <Pi 모델 폴더> --threads 4 --output <새 jsonl>`.
실제 받아쓴 문장을 `VoiceTools.decide_text()`로 보내는 실험 경로다. 기존 `--natural gemini-text`의
페이지 전용 구현과 혼동하지 않는다. 본편 기본 경로와 Pi 실행본은 이번 비교로 변경하지 않았다.
최종 검사: 본편 오프라인 21개, 실험 도구 검사 9개 통과. 외부 API는 8회, HTTP 오류·재시도 없음.

### 11월 27일 — 원음 Decisions 도구 분리 초기 구현

**현재 지시: 사용자가 1초 초과 시 중단 기준을 명시적으로 해제했다.** 지연은 측정·보고하되
1초를 이유로 시험을 중단하거나 구현을 포기하지 않는다. 아래의 1초 중단 기록은 이전 지시에 따른 이력이다.

사용자가 도구별 2차 Decisions 호출을 승인하여 Windows 작업본에 구현했다. `--natural gemini`는
STT 없이 원음 WAV → 도구 선택으로 들어가며, 자료 찾기와 시간 설정만 같은 원음을 다시 보내
해당 도구의 질문·선택지·문맥으로 판단한다. 기존 STT Gemini는 `--natural gemini-text`로 남겼다.
핵심은 [voice_tools.py](voice-remote/voice_tools.py), 타이머는 [timer_controller.py](voice-remote/timer_controller.py),
LED·주기적 시간 표시는 [status_indicator.py](voice-remote/status_indicator.py)다.

초기 구현은 정식 시연 이전의 별도 실험이었다.
Pi 캐시 `/home/team8/.cache/voice-tools-smoke-rxIY4W`에서 한국어 합성 WAV 6개, 실제 API 8호출로
초기 구현을 검사했다. 명령과 인자가 모두 맞은 것은 3/6. 2차까지 간 두 건은 1.382초와
1.455초였으며, 다음 장을 타이머 시작으로 오판한 사례도 있었다. 실제 발표자 음성 시험은 아니다.
[건별 결과](experiments/audio-command/results/tool-smoke.jsonl)

초기 1차 입력에는 `pdf_active=true, timer_state=PAUSED`가 들어 있었고 타이머에 치우친
예시가 있었다. 사용자가 입력 문맥의 영향을 지적하여, 현재 작업본의 1차 입력에서는 상태를
제거하고 첨부 발화만 판단 대상으로 명시했다. 예시를 제거하고 시간 설정/단순 시작의 경계를
분명히 했다. 2차 문맥은 자료 찾기에는 문서명·현재/최근 쪽과 각 쪽 발췌문, 타이머에는
현재 상태·설정 시간·남은 시간으로 제한한다. 실제 원음이 어느 단계에도 STT 문장으로 바뀌지 않는다.

수정 후 같은 “다음 슬라이드” WAV의 1차만 재시험하여 `next_slide`, 신뢰도 0.9917을 얻었다.
기존 응답은 `start_timer`, 0.5064였다. 그러나 API만 1.610초(최초 WAV 준비는 별도 0.175초)여서
당시 1초 기준에 따라 나머지 5건을 호출하지 않았다. 이후 사용자가 기준을 해제하여 남은 시험을 재개했다.
선택 기준도 바뀌었으며 이 첫 한 건만으로는 상태 제거만의
효과나 전체 정확도를 입증하지 않는다. [재개 후 1차 6건](experiments/audio-command/results/tool-router-context-smoke.jsonl)

1초 기준 해제 후 나머지 1차 시험과 전체 2단계 경로를 완료했다. 수정한 구성은 같은 6개에서
1차 도구 선택 4/6, 최종 동작·인자 4/6이었다. 내용 찾기와 “2분으로 맞추고 바로 시작”은
`none`으로 잘못 거절했다. 다음 장·12쪽 이동·일시정지·금지 요청은 맞았다.
전체 중앙값 0.952초, 12쪽 이동(2호출)은 1.498초. 기본 신뢰도 0.8은 올바른 12쪽 이동을
추가로 막으므로 기본 실행 정책까지 포함하면 3/6이다. 숫자를 높여 거절하는 것은 개선이 아니다.
[전체 결과](experiments/audio-command/results/tool-context-full-smoke.jsonl) ·
[재현 스크립트](experiments/audio-command/tool_smoke.py)

추가로 질문과 선택지를 그대로 두고 **1차 텍스트 블록만 제거**한 비교도 했다.
4건의 1차만 비교하면 작업 설명 포함 2/4 → 원음만 3/4로 바뀌었으나,
같은 6건 전체 경로는 원음만 3/6으로 작업 설명 포함 4/6보다 떨어졌다.
“2분 맞추고 바로 시작”은 `configure_timer`와 `set_start_timer`를 골랐지만 분·초가 모두
`unknown`이라 실행되지 않았다. 일시정지는 `start_timer`로 오판했다.
원음만 전체 지연 중앙값 1.111초, 신뢰도 0.8 적용 시 2/6.
**최종 작업본은 짧은 작업 설명만 포함하는 구성으로 되돌렸다.** 원음만 입력도 API 클라이언트의
`context=None`으로 재현할 수 있지만 기본값은 아니다. 비교 도중 STT는 한 번도 사용하지 않았다.
[문맥 블록만 제거한 비교](experiments/audio-command/results/tool-router-audio-only.jsonl) ·
[원음만 전체 결과](experiments/audio-command/results/tool-audio-only-full-smoke.jsonl)

신뢰도 0.8 미만의 실행 결과는 중단하도록 추가했다. 이 값은 검증된 정확도 보장이 아니다.
초기 6개 응답에 이 기준을 적용하면 올바른 자료 찾기와 일시정지도 막혀, 5개 실행 요청이
모두 거절된다. 따라서 차단 정책을 인식 개선으로 보고하면 안 된다.

초기 원음 Decisions의 구현 범위는 다음/이전/첫/마지막 쪽, 전체화면 전환, 확대/축소, 특정 쪽 찾기,
1초~120분 타이머 설정·시작·일시정지·재개·조회·초기화다. 이 모드의 내용 찾기는 254쪽 이하의
모든 쪽 설명을 2차에 넣는다. 이후 STT 도구 모드에는 별도 PDF 색인을 추가했다. 타이머는 별도 Python 스레드와
monotonic 마감 시각을 사용한다. 마지막 1분 LED 점멸, 종료 5초 빠른 점멸보다 녹음 표시가 우선한다.
커널 점멸 기능을 추가한 것은 아니며 기존 GPIO/ALSA/uinput 경로를 사용한다.

검증 명령: `python -m unittest discover -s voice-remote/tests -v`.
오프라인 21개 검사는 원음 전달·도구 문맥 분리·실행 취소·타이머/LED 동시 동작·신뢰도 차단을 검증한다.
테스트와 API 시험 보조는 사용자가 지정한 GPT-6.2 Sol 에이전트가 맡았고 본편 구현은 주 에이전트가 했다.
로컬 변경 전 백업은 `보관본/before-tool-decisions-*.zip`이다. 아래는 이전 단계의 검토 기록이다.

### 11월 27일 — 원음 Gemini 비교와 사용자 제약

사용자는 Gemini Decisions를 메인에 활용하고 발표 타이머를 연결하기를 원한다. 로컬
STT가 숫자와 단위를 정확히 받아쓴다는 전제의 파싱은 거부했다. 원음 Decisions와
원음 Gemini 3.5 Flash-Lite를 Pi에서 비교한 기록은 [원음 실험](experiments/audio-command/README.md)에 있다.
한국어 합성 음성 54개에서 동작과 인자가 모두 맞은 건수는 각각 23/54, 42/54,
응답 중앙값은 각각 1.091초, 1.731초였다. 실제 발표자 음성 검증은 아니다.

사용자는 이 단계에서 **응답이 1초를 넘으면 중단**, **숫자 선택지를 계속 늘리는 접근은 부적절**하다고
명시했다. 이후 1초 중단 기준은 명시적으로 해제했다. 당시 중단 확인 시 최초 54쌍 측정은 이미 끝나 있었고 추가 모델 시험은 취소했다.
이후 사용자가 도구별 2차 Decisions 방식을 승인했다. 최신 작업 상태는 맨 위 절을 따른다.
여기서 중단한 것은 이전의 모든 인자를 한 번에 고르는 비교다. 대규모 비교를 임의로 재개하지 않는다.
Pi 주소는 기존 Tailscale IP가 맞고 team8 계정 비밀번호 인증으로 연결된다. 비밀번호는
문서에 기록하지 않는다. 실험 환경은 `~/.cache/audio-command-JRqTgk`에 별도로 두었다.

### 도구 분리 구현 전 상태

이 시점에는 음성 리모컨과 USB 마이크 점검이 보드에 올라갔고, 팀원의 발표 타이머는 설계 검토 단계였다.
사용자는 강의 예제를 바탕으로 학부생이 직접 설명할 수 있는 구현을 원했다.

| 주제 | 당시 상태와 확인할 곳 |
|---|---|
| 본편 | Pi 단독 영어 음성 PDF 리모컨. GPIO17 버튼을 누르는 동안 녹음하고 GPIO18 LED로 녹음 상태를 알린다. 카메라와 추가 부품 없이 구성했다. 별도 Gemini 자연어판도 보존한다. [본편](voice-remote/voice_remote.py) · [실행 안내](voice-remote/README.md) |
| 마이크 드라이버 | 팀이 실제 수정한 핵심 커널 작업. USB 패킷에서 입력이 포화되는지 측정하므로 음성 인식용 리샘플링 전의 값을 얻는다. 이어서 할 실물 검증은 같은 발표자가 같은 거리에서 말했을 때 게인 조절 전후의 차이를 보는 것이다. [강의 광도 계산](labs/w12/kernel/02-uvc-luminance.patch) · [마이크 드라이버 변경](voice-remote/driver/usb-mic-check.patch) · [점검 코드](voice-remote/mic_check.py) |
| 발표 타이머 | 팀원 Python 원본이 있다. 음성·LED·본편과의 연결은 제안 단계다. 아래에 두 가지 재현 결과와 마지막 설계 논의를 기록했다. |
| 발표 속도 | 아이디어 단계다. 본편은 버튼을 누른 동안의 명령만 수집한다. 발표 전체의 발화 속도를 추정할 녹음이나 단어·음절 측정값은 현재 없다. |

작업 폴더는 Windows의 `C:\Users\koho5\Documents\임베디드시스템 프로젝트`, 보드 접속은 `ssh team8@100.104.176.13`, 보드 프로젝트는 `~/Project/voice-remote`다. 11월 27일 SSH로 실행 커널 `6.18.64-v8-uvc`, 수정한 모듈의 경로 `/lib/modules/6.18.64-v8-uvc/updates/snd-usb-audio.ko`, ALSA 항목 `Mic Check Stats`를 재확인했다. 발표자 점검은 Pi 프로젝트 폴더에서 `python3 mic_check.py`로 시작한다. Windows에서 같은 모듈을 재빌드하는 명령은 `wsl -d Ubuntu -u root -- bash ./cross-compile/build-team8.sh mic-check`다. [빌드 환경](cross-compile/README.md)

### 팀원 타이머의 통합 전 설계와 재현

**팀원 원본**은 분·초 설정, 시작·일시정지·재개, 남은 시간 조회, 3·2·1분 전 및 종료 이벤트를
Python으로 구현했다. 파일의 “버튼 2” 문구는 당시 구상이다. 음성 명령, 경과 시간 표시,
LED 점멸은 이후 통합 과정에서 연결했다. [팀원이 보낸 코드](<../../.paseo/uploads/upload_6c90cfbe-9190-4111-be8d-7f7c4326688d/timer_controller.py>) · [팀원이 보낸 설명](<../../.paseo/uploads/upload_5ba75dd3-b32b-49c5-8e45-e89144fe9526/timer_controller.py 설명.txt>)

발표 시간과 알림 시점은 팀원의 Python 코드가 맡고, 기존 GPIO 출력 드라이버에 점멸
시작·중지를 추가하는 안도 검토했다. 현재 구현은 사용자 공간의 `StatusIndicator`가 LED를 조작하며,
녹음 표시를 타이머 점멸보다 우선한다. [녹음 처리](voice-remote/voice_remote.py) ·
[LED 표시 코드](voice-remote/status_indicator.py) · [GPIO 드라이버](voice-remote/driver/mygpio_output.c)

대안으로 발표 시작 시 커널 `hrtimer`에 경고 시각과 종료 시각을 예약하는 설계도 검토했다. 이 방식에는 “앱이 멈추거나 지연돼도 첫 경고가 정시에 시작돼야 한다”는 독립적인 요구가 있을 때 실익이 있다. 팀원이 쓴 `time.monotonic()`도 마감 시각을 기준으로 계산하므로 1초씩 세며 오차가 누적되는 구조는 아니다. 보드의 시계는 `arch_sys_counter`, 타이머 인터럽트 장치는 `arch_sys_timer`, 팀 커널 설정은 `CONFIG_HIGH_RES_TIMERS=y`다. 20ms 만료를 100회 측정한 중앙값은 커널 만료 처리 지연 1.4µs, Python 관찰 지연 11.3µs였다. 측정 대상은 `timerfd`였고 실물 LED 핀과 음성 인식 부하 중 지연은 미측정이다. 현재 발표 타이머용 커널 코드는 없다.

**11월 28일 통합에서 해결한 두 가지 재현 사례**

1. 기본 알림이 3·2·1분일 때 30초를 설정하고 시작하면 세 알림이 즉시 함께 발생한다. 짧은 시연용 타이머에는 시작 시간보다 긴 알림을 제외할 필요가 있다.
2. 12분 타이머를 시작한 뒤 추가 조작 없이 끝까지 진행하면 같은 호출에서 `FINISHED`와 `IDLE_RESET`이 함께 발생한다. 종료 후 10분을 기다리려면 유휴 시간의 기준을 종료 시점으로 갱신해야 한다.

### 마이크 점검과 중간발표 본편의 배경

**11월 27일 추가된 마이크 드라이버 실습**은 발표 전에 Pi에서 `python3 mic_check.py`를 실행해 입력 상태를 점검하는 기능이다. 팀이 수정한 `snd-usb-audio`가 USB 수신 패킷에서 직접 측정하고, Python은 측정값을 읽어 필요하면 실제 마이크 게인을 조절한다. Pi의 5초 녹음 두 번에서 원본 PCM의 최대값(4,958 및 9,096), 한계 도달 수(각 0), 샘플 수(각 240,000)가 드라이버와 일치했다. 게인 쓰기와 복원은 시험용 측정 입력으로 확인했다. 발표자 음성으로 게인 조절 전후의 왜곡 감소를 확인하는 것은 남아 있다. [드라이버 변경](voice-remote/driver/usb-mic-check.patch) · [점검 프로그램과 시연 방법](voice-remote/README.md#발표-전-usb-마이크-점검)

2026년 11월 25일 기준. 팀이 중간발표 시연 대상으로 정한 것은 **라즈베리파이에서 단독으로 동작하는 음성 발표 리모컨**이다. 발표자가 버튼을 누르고 `one two`라고 말하면 Pi에 열린 PDF가 12쪽으로 이동한다. `next`와 `previous`로 한 장씩 넘길 수도 있다. 처음 아이디어는 질의응답 중에 키보드로 돌아가지 않고 앞쪽 자료를 다시 여는 것이었다.

팀은 수업에서 따라 쓴 C·Python 예제를 바탕으로, 수강한 학부생이 직접 설명할 수 있는 수준의 코드를 원했다. 로컬판은 영어 명령 세 종류로 범위를 좁혔다. 자연스러운 한국어 문장으로 주제를 찾는 Gemini판은 별도 실행 경로로 함께 보관하고 있다.

## 과제 조건을 확인할 원본

사용자가 처음 보여 준 **Term Project** 이미지의 원본은 **W11 PDF 32쪽**이다.
강의 PDF와 배포 파일은 이 PC의 [강의 원본 폴더](<../../Downloads/임베디드시스템_라즈베리파이>)를 가리킨다.
강의 원본, `labs/`의 실습 자료, `cross-compile/`의 빌드 자료와 팀 첨부파일은 로컬에서 여는 링크다.
GitHub에서는 소스와 실험 기록 링크를 사용할 수 있다.

| 원본 | 이 프로젝트와 연결되는 부분 |
|---|---|
| [W11 Device Driver 2](<../../Downloads/임베디드시스템_라즈베리파이/W11_Device_Driver2.pdf>) | **32쪽**에 수업의 `mygpio.py`를 사용한 자유 응용 제작, 출력·입력·이벤트 감지 예시, 고가 외부 장비 제한이 있다. 직접 file operations를 작성하거나 기존 Linux 서브시스템을 활용하면 가점이라고 명시한다. **33쪽**은 중간발표를 ‘계획공유’로 표기하고 A·B 일정을 각각 싣는다. 팀에 적용되는 일정은 확인되지 않았다. |
| [W10 Device Driver](<../../Downloads/임베디드시스템_라즈베리파이/W10_Device_Driver.pdf>) | **15쪽**은 LED 출력 목표와 앱·라이브러리·드라이버 연결, **17–27쪽**은 문자 드라이버와 `open/ioctl/write/release`, **28–30쪽**은 등록·설치·LED 테스트다. 이 33쪽짜리 PDF 자체가 현재 Pi 시연 자료이기도 하다. |
| [W11 버튼 실습](<../../Downloads/임베디드시스템_라즈베리파이/W11_Device_Driver2.pdf>) | **15–18쪽**은 `gpiod`로 버튼 입력을 읽는 예제, **21–29쪽**은 이벤트와 콜백이다. 특히 **25쪽**의 `button_callback.py`가 발표 리모컨 버튼 처리의 출발점이다. |
| [W9 Board Setup and Module](<../../Downloads/임베디드시스템_라즈베리파이/W9_Board_Setup_and_Module.pdf>) · [W12 Device Driver 3](<../../Downloads/임베디드시스템_라즈베리파이/W12_Device_Driver3.pdf>) | W9의 **24, 31, 33쪽**은 LED·커널 모듈 기초, W12의 **2–7쪽**은 커널 소스와 크로스컴파일 환경이다. W12의 V4L2·UVC는 카메라를 사용한 수업 사례다. 팀이 선택한 입력 장치는 USB 마이크다. |

- **W10 배포 자료** [실습 ZIP](<../../Downloads/임베디드시스템_라즈베리파이/W10_실습자료.zip>) ·
  [출력 드라이버 소스](<../../Downloads/임베디드시스템_라즈베리파이/mygpio_output.c>)
- **W12 배포 자료** [mycv1.py](<../../Downloads/임베디드시스템_라즈베리파이/mycv1.py>) ·
  [mycv2.py](<../../Downloads/임베디드시스템_라즈베리파이/mycv2.py>) ·
  [Linux 소스 안내 파일](<../../Downloads/임베디드시스템_라즈베리파이/linux zip.txt>)
- **프로젝트 실습** [실습 목록](labs/README.md)에서 배포본 복사, 슬라이드 복원, 과제 풀이 예시의
  출처를 확인할 수 있다. [커널과 모듈 빌드 기록](cross-compile/README.md)

## 수업 코드에서 실제로 달라진 부분

| 비교 대상 | 확인할 동작 |
|---|---|
| [W10 출력 드라이버](labs/w10/mygpio_output.c) → [팀의 출력 드라이버](voice-remote/driver/mygpio_output.c) | 수업 드라이버의 출력 경로를 재사용했다. 팀 버전은 `file_operations`에 `.read = mygpio_read`를 연결한다. BCM2711의 `GPLEV0`에서 선택한 핀의 레벨을 읽어 사용자 공간에 돌려준다. 로그의 LED 확인값은 GPIO 핀 레벨이다. |
| [W11 실습 라이브러리](labs/w11/ex4/mygpio.py) → [팀의 mygpio.py](voice-remote/mygpio.py) | LED는 `/dev/mygpio_output`에 쓰고 `read_output()`으로 읽는다. 버튼 입력은 `gpiod`를 사용한다. 팀 버전은 `BOTH`로 누름과 뗌을 모두 받는다. |
| [W11 버튼 콜백](labs/w11/ex4/button_callback.py) → [시연 본편](voice-remote/voice_remote.py) | `button_callback()`은 버튼 상태를 기록한다. `run_remote()`가 버튼을 기다리고 `record_while_pressed()`가 녹음과 LED를 처리한다. 마이크 데이터가 들어오면 LED가 켜지고, 버튼을 떼면 LED가 꺼진다. |

보드는 **Raspberry Pi 4B**, 버튼은 **BCM GPIO17**, LED는 **BCM GPIO18**이다. 팀 보드 커널과 맞춘 드라이버 빌드 환경, 원본 실습 모듈과 팀 모듈의 위치는 [크로스컴파일 기록](cross-compile/README.md)에 있다.

## 로컬 시연에서 말 한마디가 화면까지 가는 경로

1. [audio.py](voice-remote/audio.py)가 ALSA의 `arecord`로 USB 마이크에서 녹음한다. 버튼을 뗀 직후 끝음절을 담을 시간을 0.2초 둔 다음, 음성 인식에 넘길 WAV를 만든다.
2. [digits.py](voice-remote/digits.py)는 Pi에 설치된 **영어 소형 Vosk 모델**을 사용한다. 숫자와 두 이동 명령을 인식 후보로 등록한다. `parse_slide_command()`는 `one two`와 `twelve`를 모두 12로 바꾼다. 팀이 작성한 부분은 명령 목록, 쪽 번호 변환, 범위 확인이다.
3. [keyboard.py](voice-remote/keyboard.py)는 Linux 입력 서브시스템의 `/dev/uinput`을 `python-evdev`로 사용한다. MuPDF의 12쪽 이동 단축키는 **1, 2, g**다. `next`는 Page Down, `previous`는 Page Up으로 보낸다.

중간발표용으로 확인한 실행 위치는 Pi의 `~/Project/voice-remote`다. VNC 터미널에서 수업 PDF를 열고 본편을 직접 실행한 뒤, 키 입력을 받을 MuPDF 창을 선택한다.

```bash
cd ~/Project/voice-remote
mupdf-gl ~/Documents/W10_Device_Driver.pdf &
.venv/bin/python voice_remote.py --language en --slide-commands --pages 33
```

같은 시연 모드를 여는 바탕화면 아이콘은 **Voice Remote Local**이다. 기존
**Voice Remote Test**의 Gemini판은 한국어 받아쓰기, 현재·최근에 본 쪽, 자료의
쪽별 발췌문을 사용한다. 최신 음성·타이머 모드는 문서 첫머리의 **Jev Voice Test** 경로에서
실행한다. 모드 사용법과 버튼 입력부터 키 전송까지의 설명은 [실행 안내](voice-remote/README.md)와
[코드 가이드](voice-remote/CODE_GUIDE.md)에 있다.

## 검증 기록과 해석 범위

- **실제 화면 이동.** Pi에서 네트워크 접근을 차단하고 저장된 영어 음성을 인식시켰다. 33쪽짜리 W10 PDF에서 `one two → next → previous`를 차례로 처리해 MuPDF 창 제목이 **12/33 → 13/33 → 12/33**으로 바뀌는 것을 확인했다. 33쪽에서 `ninety nine`은 이동을 일으키지 않았다.
- **모델 선택 근거.** 같은 Pi에서 영어 합성 음성 두 목소리로 만든 22개 녹음을 비교했다. 유효 명령 14건은 Vosk **14/14**, SenseVoice **11/14**였다. 이동하지 않아야 할 8건은 둘 다 **8/8**이었다. 모델을 미리 로드한 뒤 WAV 인식과 명령 변환에 걸린 시간의 중앙값은 각각 **148 ms**, **443 ms**였다. Pi의 건별 원자료는 `~/.cache/team8-slide-commands-9FTEGm/vosk-sense-comparison.json`이다. 이 시간에는 발화·녹음과 PDF 화면 갱신이 포함되지 않는다.
- **현장 검증 범위.** 버튼 입력 대기 상태인 `Ready`, 드라이버 경로, 합성 음성 재생에 따른 실제 페이지 이동을 확인했다. 팀원이 물리 버튼을 누르고 발표장 마이크에 말했을 때의 인식률과 전체 지연은 아직 측정하지 않았다.
- **다른 실험의 기록.** [한국어 숫자·단어 가중치·임베딩 비교](experiments/ko-options/README.md)와 [자유 발화·분류기 실험](experiments/natural-voice/README.md)은 자연어 방식도 검토한 배경을 담고 있다. 언어, 녹음, 명령 집합이 달라 위 영어 시연 결과와는 측정 조건이 다르다.
