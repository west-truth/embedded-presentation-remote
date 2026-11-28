# 음성 발표 리모컨 코드 상세 가이드

> 11월 27일 도구 분리 작업본: `--natural gemini`는 STT 없이 [voice_tools.py](voice_tools.py)의
> 원음 Decisions를 사용한다. [timer_controller.py](timer_controller.py)와
> [status_indicator.py](status_indicator.py)가 시간 및 LED 표시를 맡는다.
> 아래 STT 중심 설명은 기존 로컬판/`gemini-text` 경로의 배경 설명이다.
> 최신 구현과 미통과 시험 결과는 [README](README.md#원음-gemini-도구-모드-현재-작업본-시험-중)와
> [HANDOFF](../HANDOFF.md)를 따른다. Pi 본편은 아직 교체하지 않았다.

이 문서는 라즈베리 파이 4B(Pi 4B) 기반 **말한 페이지로 이동하는 음성 발표 리모컨** 프로젝트의 최신 코드를 처음부터 끝까지 이해하기 쉽게 풀어 쓴 설명서다.  
특히 수업의 **Term Project 요구사항(`mygpio.py` 활용, 직접 작성한 커널 `file_operations`, Linux Subsystems 활용)**과 **W10~W12 강의 실습 코드에서 어떻게 확장되었는지**를 중심으로 자세히 다룬다.

> **프로젝트 한 줄 요약**  
> 발표자가 물리 버튼(GPIO17)을 누른 채 USB 마이크로 말하고 손을 떼면, 녹음 중에는 LED(GPIO18)로 상태를 표시·검증하고, 음성을 인식해 페이지 번호나 이전/다음 명령으로 바꾼 뒤, 가상 키보드(`/dev/uinput`)로 PDF 뷰어(`mupdf-gl`)에 단축키(`12g`, `PageDown`, `PageUp`)를 보내 슬라이드를 넘긴다.

배선과 설치·실행 명령어는 [README.md](./README.md)에 정리되어 있다.

---

## 목차

1. [Term Project 요구사항 매핑과 전체 구조](#1-term-project-요구사항-매핑과-전체-구조)
2. [강의 실습(W10~W12) 코드와 프로젝트 코드 비교](#2-강의-실습w10w12-코드와-프로젝트-코드-비교)
3. [본편 코드 한 줄씩 따라가기 (`voice_remote.py`)](#3-본편-코드-한-줄씩-따라가기-voice_remotepy)
4. [커널 디바이스 드라이버와 직접 작성한 `file_operations` (`driver/mygpio_output.c`, `mygpio.py`)](#4-커널-디바이스-드라이버와-직접-작성한-file_operations-drivermygpio_outputc-mygpiopy)
5. [활용한 3대 Linux Subsystems 심층 해설 (GPIO · ALSA · Input/`uinput`)](#5-활용한-3대-linux-subsystems-심층-해설-gpio--alsa--inputuinput)
6. [음성 받아쓰기(STT) 모듈 분석 (`digits.py`, `audio.py`, `live_speech.py`)](#6-음성-받아쓰기stt-모듈-분석-digitspy-audiopy-live_speechpy)
7. [명령어 해석과 자연어 판단 구조 (`page_command.py`, `decision_*.py`)](#7-명령어-해석과-자연어-판단-구조-page_commandpy-decision_py)
8. [실행 진입점과 바탕화면 테스트 창 (`desktop/`)](#8-실행-진입점과-바탕화면-테스트-창-desktop)
9. [발표 및 질의응답(Q&A) 핵심 정리](#9-발표-및-질의응답qa-핵심-정리)

---

## 1. Term Project 요구사항 매핑과 전체 구조

### 1-1. 과제 평가 항목별 구현 요약

| 과제 항목 | 요구 내용 | 우리 프로젝트의 구현 내용 | 관련 파일 |
| --- | --- | --- | --- |
| **1. `mygpio.py` 사용 (필수)** | 수업에서 만든 디바이스 드라이버 조작 파이썬 라이브러리(`output`, `input`, `add_event_detect` 등) 사용 | W10·W11의 `mygpio.py`를 확장해 버튼 입력(`IN`, `PUD_DOWN`), 양방향 에지 인터럽트(`BOTH`, `add_event_detect`), LED 출력(`OUT`, `output`), 핀 상태 읽기(`read_output`), 자원 해제(`cleanup`)를 모두 사용 | [mygpio.py](./mygpio.py), [voice_remote.py](./voice_remote.py) |
| **2. 자유 어플리케이션 (필수)** | 고가 장비 없이 외부 주변기기를 결합한 실용적인 앱 제작 | 저가형 **USB 마이크 + 택트 스위치 + LED**만으로 실제 발표에서 PDF 슬라이드를 넘기는 Push-to-Talk 음성 리모컨 구현 | 프로젝트 전체 |
| **가점 ① 직접 `file_operations` 작성** | 커널 드라이버에 직접 파일 연산(`file_operations`) 구현 | W10 출력 드라이버(`mygpio_output.c`)에 없던 **`.read = mygpio_read`** 연산을 직접 구현. BCM2711 `GPLEV0` 레지스터를 읽어 현재 출력 핀의 실제 전기적 레벨(`'1'`/`'0'`)을 사용자 공간에 반환 | [driver/mygpio_output.c](./driver/mygpio_output.c) |
| **가점 ② Linux Subsystems 활용** | 미리 구현된 리눅스 커널 서브시스템을 이용해 어플리케이션 작성 | ① **GPIO 서브시스템**(`/dev/gpiochip0`, `libgpiod`)<br/>② **ALSA 사운드 서브시스템**(`snd-usb-audio`, PCM 캡처)<br/>③ **Input / `uinput` 서브시스템**(`/dev/uinput`, 가상 키보드 주입) 총 3가지 리눅스 서브시스템 결합 | [mygpio.py](./mygpio.py), [audio.py](./audio.py), [keyboard.py](./keyboard.py) |

---

### 1-2. 전체 아키텍처 (사용자 공간 ↔ 리눅스 커널 ↔ 하드웨어)

우리 프로그램(Python)은 하드웨어를 직접 건드리지 않고, **직접 만든 커널 드라이버 1개**와 **리눅스 표준 서브시스템 3개**를 통해 하드웨어 및 데스크톱 앱(`mupdf-gl`)과 통신한다.

```mermaid
flowchart TB
    subgraph HW["하드웨어 & 외부 주변기기"]
        BTN["푸시 버튼 (BCM GPIO17, 물리 11번)"]
        LED["상태 LED (BCM GPIO18, 물리 12번)"]
        MIC["USB 마이크"]
    end

    subgraph KERNEL["Linux Kernel Space (커널 공간)"]
        GPIOD["Linux GPIO Subsystem<br/>(/dev/gpiochip0)"]
        MYDRV["직접 확장한 문자 디바이스 드라이버<br/>mygpio_output.ko (/dev/mygpio_output)<br/>.open / .ioctl / .write / ★.read / .release"]
        ALSA["Linux Sound Subsystem (ALSA)<br/>(snd-usb-audio → PCM 링 버퍼)"]
        UINPUT["Linux Input Subsystem (uinput)<br/>(/dev/uinput → 가상 키보드 장치)"]
    end

    subgraph USER["User Space (사용자 공간 Python 앱)"]
        MYGPIO["mygpio.py<br/>(GPIO 제어 라이브러리)"]
        MAIN["voice_remote.py<br/>(메인 Push-to-Talk 루프)"]
        AUDIO["audio.py + STT 모델<br/>(arecord 제어 · PCM→WAV · 음성 인식)"]
        DECIDE["decision_client.py<br/>(숫자 / 템플릿 / 자연어 명령 판단)"]
        KBD["keyboard.py<br/>(python-evdev 키 이벤트 생성)"]
        MUPDF["MuPDF 뷰어 (mupdf-gl)<br/>('1','2','g' / PageDown / PageUp 수신)"]
    end

    BTN -->|"풀다운 · 디바운스 · 양쪽 에지"| GPIOD
    GPIOD -->|"wait/read_edge_events"| MYGPIO
    MYGPIO <-->|"write('1'/'0') & read() 핀 레벨 확인"| MYDRV
    MYDRV -->|"MMIO 레지스터 제어 (GPFSEL1/GPSET0/GPCLR0/GPLEV0)"| LED
    MYGPIO <--> MAIN

    MIC -->|"16kHz 16-bit 모노"| ALSA
    ALSA -->|"arecord (plughw)"| AUDIO
    MAIN --> AUDIO
    AUDIO -->|"인식된 텍스트"| DECIDE
    DECIDE -->|"페이지 번호 또는 NEXT/PREVIOUS"| MAIN
    MAIN --> KBD
    KBD -->|"EV_KEY + SYN_REPORT"| UINPUT
    UINPUT -->|"일반 키보드 입력처럼 전달"| MUPDF
```

---

### 1-3. 폴더 안의 모든 파일 역할 한눈에 보기

처음 코드를 읽을 때는 **핵심 본편 5개 파일(`voice_remote.py` → `mygpio.py` → `driver/mygpio_output.c` → `audio.py` → `keyboard.py`)**을 먼저 읽으면 전체 뼈대가 완벽히 잡힌다. 나머지 파일들은 음성 인식 모델이나 자연어 옵션을 바꿀 때 연결되는 확장 모듈이다.

| 분류 | 파일 | 역할 요약 |
| --- | --- | --- |
| **핵심 본편** | [voice_remote.py](./voice_remote.py) | 리모컨 메인 루프(`run_remote`)와 버튼 콜백(`button_callback`). 전체 흐름을 지휘한다. |
| **GPIO & 드라이버** | [mygpio.py](./mygpio.py) | `/dev/gpiochip0`(입력·이벤트)와 `/dev/mygpio_output`(출력·읽기)을 감싼 파이썬 라이브러리 |
| | [driver/mygpio_output.c](./driver/mygpio_output.c) | BCM2711 GPIO 레지스터를 제어하고 `.read()`로 현재 핀 상태를 돌려주는 커널 모듈 |
| **오디오 & 키보드** | [audio.py](./audio.py) | `arecord` 녹음 시작·종료, 첫 캡처 대기, PCM→WAV 변환, 무음/클리핑 검사, `sherpa-onnx` 인식기 |
| | [keyboard.py](./keyboard.py) | `python-evdev`(`UInput`)로 가상 키보드를 만들고 MuPDF에 페이지 이동 키를 전송 |
| **음성 인식(STT) 옵션** | [digits.py](./digits.py) | 오프라인 영어 숫자 전용 인식기(Vosk 제한 어휘 문법) 및 자릿수 합성(`one two` → `12`) |
| | [live_speech.py](./live_speech.py) | 버튼을 누르고 있는 동안 실시간으로 PCM 파일을 읽어 미리 받아쓰는 영어 스트리밍 인식기 |
| **명령 해석 옵션** | [page_command.py](./page_command.py), [intents/](./intents/) | Hassil 문장 템플릿(`ko.yaml`, `en.yaml`)과 한국어 수사(한자어·고유어) 규칙 파서 |
| | [decision_client.py](./decision_client.py) | 모드에 따라 숫자 파서 / 규칙 파서 / 클라우드(Gemini Decisions) / PC 분류기(Kev·Gemma)로 분기 |
| | [decision_server.py](./decision_server.py), [decision_pages.py](./decision_pages.py), [decision_prompts.json](./decision_prompts.json), [start-pc.ps1](./start-pc.ps1) | PC에서 돌아가는 자연어 분류 Flask 서버와 페이지 번호 검증기, SSH 역방향 터널 실행 스크립트 |
| **실행 & GUI 테스트** | [desktop/remote_cli.py](./desktop/remote_cli.py) | 명령행 옵션(`--pages`, `--digits`, `--natural`, `--parse` 등) 해석 및 모델 준비 |
| | [desktop/control.py](./desktop/control.py), [desktop/run-tests.sh](./desktop/run-tests.sh) | Pi 바탕화면의 **Voice Remote Test** GTK 창(LED 테스트, 12쪽 이동 테스트, 음성 테스트) |

---

## 2. 강의 실습(W10~W12) 코드와 프로젝트 코드 비교

이번 리팩터링의 핵심 목표 중 하나는 **수업 실습 코드(W10~W12)의 구조를 최대한 그대로 살려, 강의 자료와 나란히 놓고 보았을 때 무엇을 응용했는지 한눈에 보이게 하는 것**이다.

### 2-1. W10 ~ W12 실습에서 가져온 것과 바꾼 것

| 주차 및 실습 파일 | 수업 코드에서 하던 일 | 우리 프로젝트에서 응용·확장한 부분 |
| --- | --- | --- |
| **W10 커널 드라이버**<br/>[labs/w10/mygpio_output.c](../labs/w10/mygpio_output.c) | `ioremap()`으로 GPIO 레지스터 매핑, `ioctl(SET_PIN)`으로 출력 핀 설정, `write()`로 HIGH/LOW 출력 | `GPLEV0` 레지스터(`+0x34`)를 읽는 **`mygpio_read()`를 직접 작성**해 `mygpio_fops.read`에 등록 |
| **W10 LED 예제**<br/>[labs/w10/led_output.py](../labs/w10/led_output.py) | `GPIO.setup(18, GPIO.OUT)` 후 1초마다 LED 깜빡이고 `finally`에서 끄고 `cleanup()` | 마이크에 실제 음성 데이터가 들어온 순간부터 버튼을 뗄 때까지만 녹음 상태 표시용으로 LED 점등 + `read_output()`으로 검증 |
| **W11 폴링 예제**<br/>[labs/w11/ex2/button_polling.py](../labs/w11/ex2/button_polling.py) | `while True:` 안에서 `time.sleep()`을 두며 버튼 상태를 반복 확인 | `run_remote()`에서 버튼이 눌릴 때까지(`while not button_down:`)와 누르고 있는 동안(`while button_down ...:`) `0.01`초 간격으로 대기 |
| **W11 콜백 예제 (25쪽)**<br/>[labs/w11/ex4/button_callback.py](../labs/w11/ex4/button_callback.py) | `GPIO.RISING` 콜백이 전역 변수 `led_state`를 토글 | 누름과 뗌을 모두 알아야 하므로 **`GPIO.BOTH`**로 바꾸고, 콜백이 전역 변수 **`button_down`**에 현재 눌림 여부만 기록 |
| **W11 `mygpio.py`**<br/>[labs/w11/ex4/mygpio.py](../labs/w11/ex4/mygpio.py) | `/dev/gpiochip0` 입력·이벤트 스레드 + `/dev/mygpio_output` 출력 통합 | `BOTH = Edge.BOTH` 상수 추가, `read_output(pin)` 함수 추가, 오류 발생 시 파일 디스크립터·라인 요청 누수 방지 |
| **W12 V4L2 카메라 실습**<br/>[labs/w12/mycv1.py](../labs/w12/mycv1.py), [auto_led.py](../labs/w12/auto_led.py) | 리눅스 V4L2 서브시스템(`/dev/video0`)에 `ioctl`·버퍼로 접근해 센서 값을 읽고 `mygpio` 제어 | 카메라(V4L2) 대신 **오디오(ALSA)**와 **입력(`uinput`)** 리눅스 서브시스템을 결합해 음성으로 PDF를 제어 |

---

### 2-2. 코드로 직접 비교하기: W11 `button_callback.py` vs 프로젝트 `voice_remote.py`

두 파일을 나란히 놓고 보면 핀 번호(`17`, `18`), 초기화, 콜백 패턴, `try / finally` 구조가 완전히 같은 뿌리에서 나왔음을 알 수 있다.

```python
# [수업 코드] labs/w11/ex4/button_callback.py
BUTTON_PIN = 17
LED_PIN = 18
led_state = GPIO.LOW

def button_callback(pin):
    global led_state
    if led_state == GPIO.HIGH:
        led_state = GPIO.LOW
    else:
        led_state = GPIO.HIGH
    GPIO.output(LED_PIN, led_state)

GPIO.add_event_detect(BUTTON_PIN, GPIO.RISING, callback=button_callback, bouncetime=50)
```

```python
# [프로젝트 코드] voice-remote/voice_remote.py
BUTTON_PIN = 17
LED_PIN = 18
button_down = False

def button_callback(pin):
    import mygpio as GPIO
    global button_down
    button_down = GPIO.input(pin) == GPIO.HIGH

GPIO.add_event_detect(BUTTON_PIN, GPIO.BOTH, callback=button_callback, bouncetime=40)
```

**왜 이렇게 바꿨을까?**
1. **`GPIO.RISING` → `GPIO.BOTH`**: 수업 예제는 버튼을 “딸깍” 누를 때마다 불을 켜고 끄는 토글 스위치였지만, 발표 리모컨은 무전기(Push-to-Talk)처럼 **누르는 순간 녹음을 시작하고 떼는 순간 녹음을 끝내야** 한다. 따라서 상승 에지(`LOW → HIGH`, 누름)와 하강 에지(`HIGH → LOW`, 뗌) 양쪽에서 모두 콜백이 불려야 한다.
2. **콜백 안에서는 `button_down` 변수만 갱신**: `mygpio.py`의 콜백은 별도 백그라운드 스레드에서 실행된다. 만약 콜백 함수 안에서 녹음을 기다리고 무거운 음성 인식까지 직접 실행하면, 그 동안 버튼에서 손을 떼는 다음 이벤트를 제때 처리하지 못한다. 그래서 콜백은 **“지금 버튼이 눌려 있는가(`True`/`False`)”**만 전역 변수 `button_down`에 기록하고 즉시 끝나며, 실제 녹음·인식·키 전송은 메인 루프(`run_remote`)가 순서대로 수행한다.

---

## 3. 본편 코드 한 줄씩 따라가기 (`voice_remote.py`)

[voice_remote.py](./voice_remote.py)에서 먼저 `run_remote()`를 읽는다. 버튼과 LED를 초기화한 뒤, 반복문 안에서 버튼을 기다리고 녹음하고 명령을 보낸다. 실제 녹음과 LED 제어는 같은 파일의 `record_while_pressed()`에 있다.

```mermaid
sequenceDiagram
    participant User as 발표자
    participant GPIO as mygpio.py<br/>(버튼 스레드 & LED 드라이버)
    participant Main as voice_remote.py<br/>(run_remote 루프)
    participant Mic as audio.py<br/>(arecord 프로세스)
    participant AI as STT + get_command()
    participant Kbd as keyboard.py<br/>(/dev/uinput → MuPDF)

    User->>GPIO: 1. 버튼 누름 (GPIO17 HIGH)
    GPIO->>Main: button_callback() → button_down = True
    Main->>Mic: start_recording("command.pcm")
    Main->>Mic: wait_for_capture() (첫 음성 바이트 대기)
    Mic-->>Main: 첫 PCM 데이터 도착 (ready = True)
    Main->>GPIO: output(18, HIGH) & read_output(18) 확인
    Note over User,Mic: LED 켜짐 확인 후 "one two" 발화

    User->>GPIO: 2. 버튼 뗌 (GPIO17 LOW)
    GPIO->>Main: button_callback() → button_down = False
    Main->>GPIO: output(18, LOW) (LED 즉시 끔)
    Main->>Mic: stop_recording(mic, 0.2) (0.2초 더 듣고 SIGINT)
    Main->>AI: pcm_to_wave() → model.recognize()
    AI-->>Main: text = "one two" → command = 12
    Main->>Kbd: send_command(12) → '1', '2', 'g' 키 전송
```

### 버튼 한 번으로 12쪽 열기

1. 수업의 W11 예제처럼 `GPIO.add_event_detect()`로 버튼 변화를 받는다. 버튼 콜백은 `button_down`에 눌렸는지만 기록한다.
2. `run_remote()`는 버튼이 눌리면 `record_while_pressed()`를 호출한다. 이 함수는 마이크에 첫 소리 데이터가 들어오면 LED를 켠다. LED가 켜졌을 때 “one two”라고 말한다.
3. 버튼을 떼면 LED를 끈다. 끝음절을 담으려고 0.2초 더 녹음한 뒤 버튼을 뗀 시각을 돌려준다. 녹음에 실패했거나 5초 동안 계속 누르면 `None`을 돌려준다.
4. 녹음이 있으면 `model.recognize()`가 WAV를 읽어 `"one two"`를 돌려준다. 로컬 영어 시연에서 `get_command()`는 [digits.py](./digits.py)의 `parse_slide_command()`를 부른다.
5. 이 함수는 `next`와 `previous`를 먼저 확인한다. `twelve`는 영어 수 이름 목록에서 위치가 12다. `one two`처럼 한 자리씩 말했으면 먼저 1을 읽고, 다음 자리에서 `1 * 10 + 2`로 12를 만든다. PDF의 쪽수를 벗어나면 이동을 건너뛴다.
6. [keyboard.py](./keyboard.py)의 `send_command(12)`가 MuPDF에 숫자 키 `1`, `2`, 이동 키 `g`를 차례로 보낸다. `NEXT`와 `PREVIOUS`는 각각 Page Down과 Page Up 키다.

프로그램이 끝나면 녹음 프로세스를 정리하고 LED를 끈 뒤 `GPIO.cleanup()`으로 핀을 반납한다.

---

## 4. 커널 디바이스 드라이버와 직접 작성한 `file_operations` (`driver/mygpio_output.c`, `mygpio.py`)

과제 슬라이드의 **필수 1번(`mygpio.py`)**과 **가점 항목(“직접 `file_operations` 작성”)**에 해당하는 핵심 파트다.

### 4-1. `mygpio.py`의 진화 과정 (W10 → W11 → 프로젝트)

수업 실습을 거치며 `mygpio.py`가 어떻게 발전했는지 알면 전체 구조가 아주 쉽게 읽힌다.

1. **[W10 (`labs/w10/mygpio.py`)](../labs/w10/mygpio.py)**: 전역 변수 `_output_fd` 하나로 오직 **핀 1개의 출력(`OUT`)**만 가능했다.
2. **[W11 실습 2 (`labs/w11/ex2/mygpio.py`)](../labs/w11/ex2/mygpio.py)**: 여러 핀을 동시에 쓰도록 딕셔너리(`output_fds`, `input_requests`) 구조로 바꾸고, `gpiod`를 이용한 **버튼 입력(`IN`, 풀업/풀다운)**을 추가했다.
3. **[W11 실습 4 (`labs/w11/ex4/mygpio.py`)](../labs/w11/ex4/mygpio.py)**: 백그라운드 스레드(`_event_loop`)로 에지 이벤트를 감시해 콜백을 호출하는 **`add_event_detect()`**를 추가했다.
4. **[프로젝트 (`voice-remote/mygpio.py`)](./mygpio.py)** — 팀이 확장한 4가지:
   - **`BOTH = Edge.BOTH` 추가**: 상승·하강 에지를 모두 감지해 Push-to-Talk 구현.
   - **`read_output(pin)` 추가**: 우리가 커널 드라이버에 새로 만든 `.read()`를 `os.read(output_fds[pin], 1)`로 호출해 현재 출력 핀의 실제 레벨(`0` 또는 `1`)을 정수로 반환. (만약 `.read()`가 없는 구버전 W10 드라이버가 올라가 있으면 친절한 `RuntimeError` 발생)
   - **`setup()`의 `fd` 누수 방지**: `os.open()` 성공 후 `fcntl.ioctl()`에서 실패하면 `os.close(fd)`로 즉시 닫고 예외를 던짐.
   - **`add_event_detect()`의 안전한 재요청**: `input_requests.pop(pin).release()`로 먼저 딕셔너리에서 꺼내 해제한 뒤 에지·디바운스 설정을 넣어 다시 요청함(중간 실패 시 `cleanup()`에서 이중 해제 방지).

---

### 4-2. 문자 디바이스 드라이버의 동작 원리 (`driver/mygpio_output.c`)

리눅스는 “모든 것을 파일처럼 다룬다(Everything is a file)”는 철학을 따른다. 하드웨어 레지스터는 커널 공간에서만 직접 접근할 수 있으므로, 커널 모듈이 **`/dev/mygpio_output`이라는 문자 장치 파일(Character Device)**을 만들어 주고 사용자 프로그램(Python)의 파일 시스템 콜을 하드웨어 동작으로 번역한다.

#### ① 모듈 적재와 MMIO 매핑 (`mygpio_init`, `mygpio_exit`)
- **MMIO(Memory-Mapped I/O)와 `ioremap()`**:  
  Pi 4B의 SoC인 **BCM2711**에서 GPIO 컨트롤러 레지스터들은 물리 메모리 주소 **`0xFE200000`**에 자리 잡고 있다. 하지만 리눅스 커널 코드는 물리 주소를 직접 역참조할 수 없고 커널 가상 주소를 써야 한다.  
  따라서 모듈이 로드될 때 `gpio_base = ioremap(0xFE200000, 0x1000)`을 호출해 물리 주소 영역 4KB를 커널 가상 주소 `gpio_base`에 매핑한다. 이후 `readl(주소)` / `writel(값, 주소)` 함수로 32비트 레지스터를 안전하게 읽고 쓴다.
- **장치 번호 등록 (`register_chrdev`)**:  
  주 번호(Major Number) **`340`**과 이름 `"mygpio_output"`, 그리고 함수 포인터 표인 **`mygpio_fops`**를 커널에 등록한다. `/dev/mygpio_output` 파일이 주 번호 `340`으로 만들어져 있으므로, 이 파일을 대상으로 호출하는 모든 연산이 아래 표처럼 우리 C 함수로 직결된다.

```c
static const struct file_operations mygpio_fops = {
    .owner          = THIS_MODULE,
    .open           = mygpio_open,
    .release        = mygpio_release,
    .read           = mygpio_read,      // ★ 프로젝트에서 직접 추가한 file operation!
    .write          = mygpio_write,
    .unlocked_ioctl = mygpio_ioctl,
};
```

#### ② Python 호출 ↔ 커널 `file_operations` ↔ BCM2711 레지스터 매핑

| Python (`mygpio.py`) | 시스템 콜 | 커널 드라이버 함수 | 커널 내부 및 BCM2711 레지스터 동작 |
| --- | --- | --- | --- |
| `os.open("/dev/mygpio_output", os.O_RDWR)` | `open` | `mygpio_open()` | 열린 파일 객체의 전용 공간 `file->private_data`를 `GPIO_NOT_SET`(28)로 초기화 (`read`도 쓰므로 `O_RDWR`로 염) |
| `fcntl.ioctl(fd, SET_PIN, 18)` | `ioctl` | `mygpio_ioctl()` | `cmd == SET_PIN` 및 핀 번호(`0~27`) 검사 → `private_data = 18` 저장 → `GPCLR0`로 먼저 LOW 초기화 → `GPFSEL1`의 24~26번 비트를 `001`(출력)로 설정 |
| `os.write(fd, b"1")` / `b"0"` | `write` | `mygpio_write()` | `copy_from_user()`로 1바이트 복사 → `'1'`이면 `GPSET0`에 `1U << 18` 기록(HIGH), `'0'`이면 `GPCLR0`에 `1U << 18` 기록(LOW) |
| **`os.read(fd, 1)`** | **`read`** | **`mygpio_read()`** | **`GPLEV0`(`+0x34`) 레지스터를 읽어 18번 비트 확인 → `'1'` 또는 `'0'`을 `copy_to_user()`로 사용자 버퍼에 전달** |
| `os.close(fd)` | `close` | `mygpio_release()` | `GPFSEL1`의 24~26번 비트를 `000`(입력)으로 되돌려 핀을 안전하게 초기화 |

> **`file->private_data`는 왜 쓸까?**  
> 만약 전역 변수 하나에 핀 번호를 저장하면, 핀 2개(예: GPIO18, GPIO23)를 열었을 때 서로 덮어써 버린다(W10 과제의 핵심 주제). 커널은 `open()`할 때마다 독립적인 `struct file` 구조체를 만들어 주므로, 그 안의 `file->private_data`에 핀 번호를 넣어 두면 각 파일 디스크립터(`fd`)마다 자기 핀 번호를 독립적으로 기억한다.

---

### 4-3. BCM2711 레지스터 비트 연산 눈으로 확인하기 (LED = GPIO18)

BCM2711의 GPIO 레지스터는 모두 **32비트(4바이트)**다.

1. **기능 선택 (`GPFSEL0` ~ `GPFSEL2`, 오프셋 `0x00` ~ `0x08`)**:
   - 핀 하나당 **3비트**를 쓴다 (`000` = 입력, `001` = 출력). 따라서 레지스터 하나(32비트)가 핀 10개를 담당한다.
   - GPIO18의 위치 계산:
     - 몇 번째 레지스터? `reg_index = 18 / 10 = 1` → **`GPFSEL1`** (`gpio_base + 0x00 + 1 * 4 = gpio_base + 0x04`)
     - 몇 번 비트부터? `bit = (18 % 10) * 3 = 8 * 3 = 24` → **24~26번 비트**
   - 다른 핀(GPIO10~17, 19)의 설정은 건드리지 않고 GPIO18만 바꾸기 위해 **Read-Modify-Write**를 수행한다:
     ```c
     value = readl(reg);           // 1. 현재 GPFSEL1 32비트 읽기
     value &= ~(0x7U << 24);       // 2. 24~26번 3비트를 000으로 클리어 (0x7 = 111₂)
     value |=  (0x1U << 24);       // 3. 24~26번 비트에 001(출력 모드) 덮어쓰기
     writel(value, reg);           // 4. 다시 레지스터에 기록
     ```
   - 또한 `mygpio_ioctl()`은 출력 모드로 전환하기 **직전에** 먼저 `writel(1U << selected_pin, gpio_base + GPCLR0_OFFSET)`을 실행해, 출력 전환 순간 이전 잔류 값 때문에 LED가 잠깐 번쩍이는 글리치(glitch)를 방지한다.

2. **출력 HIGH / LOW 설정 (`GPSET0` `+0x1C`, `GPCLR0` `+0x28`)**:
   - 핀 하나당 **1비트**다(0~31번 비트가 GPIO0~31). `1`을 쓴 핀만 동작하고 `0`을 쓴 비트는 아무 영향이 없으므로 `readl()` 없이 곧바로 `1U << 18` (`0x00040000`)만 쓰면 된다.

---

### 4-4. 직접 작성한 `mygpio_read()` 한 줄씩 완전 분석

[W10 원본 드라이버](../labs/w10/mygpio_output.c)에는 출력만 있고 현재 핀 상태를 읽는 기능이 없었다. 우리 팀은 `GPLEV0_OFFSET` (`0x34`)을 추가하고 아래 `mygpio_read()` 함수를 작성했다.

```c
/* Each read returns a fresh sample of the selected pin's level. */
static ssize_t mygpio_read(struct file *file, char __user *buf, size_t count, loff_t *offset)
{
    unsigned int selected_pin = (unsigned int)(unsigned long)file->private_data;
    u32 levels;
    char value;

    if (count == 0)
        return 0;
    if (selected_pin > GPIO_MAX)
        return -EINVAL;

    levels = readl(gpio_base + GPLEV0_OFFSET);
    value = (levels & (1U << selected_pin)) ? '1' : '0';
    if (copy_to_user(buf, &value, 1))
        return -EFAULT;

    return 1;
}
```

1. **인자 검증 (`count == 0`, `selected_pin > GPIO_MAX`)**:
   - 0바이트 읽기를 요청하면 표준 규약대로 `0`을 반환한다.
   - 아직 `ioctl(SET_PIN)`으로 핀을 고르지 않은 상태(`GPIO_NOT_SET = 28`)에서 읽기를 시도하면 `-EINVAL`(Invalid argument) 오류를 반환해 잘못된 레지스터 접근을 막는다.
2. **실제 핀 전압 레벨 읽기 (`GPLEV0`, 오프셋 `0x34`)**:
   - `GPLEV0` 레지스터는 핀이 입력 모드이든 출력 모드이든 상관없이 **현재 물리 핀에 걸려 있는 실제 디지털 레벨(GPIO0~31)**을 실시간으로 반영한다.
   - `levels & (1U << 18)`로 18번 비트만 마스킹해 켜져 있으면 문자 `'1'`, 꺼져 있으면 `'0'`을 만든다.
3. **`copy_to_user(buf, &value, 1)`로 커널 → 사용자 공간 안전 복사**:
   - 사용자 공간 포인터(`char __user *buf`)에 `*buf = value`처럼 직접 대입하면 페이지 폴트나 커널 보안 문제가 생길 수 있으므로 반드시 `copy_to_user()`를 쓴다.
   - `copy_to_user()`는 **복사하지 못한 바이트 수**를 돌려주므로 `0`이 성공이고, 0이 아니면 잘못된 메모리 주소 오류인 `-EFAULT`를 반환한다.
4. **왜 `*offset`을 증가시키지 않고 `return 1`을 할까?**
   - 일반 텍스트 파일은 한 번 읽으면 파일 위치(`*offset`)가 끝으로 이동해 두 번째 읽기에서 EOF(`0`)가 나온다.
   - 하지만 하드웨어 상태 레지스터는 같은 `fd`로 녹음할 때마다 수십 번 반복해서 현재 상태를 읽어야 하므로, 오프셋과 무관하게 호출할 때마다 최신 `GPLEV0` 샘플 1바이트를 읽어 주고 읽은 바이트 수 `1`을 반환한다.

---

## 5. 활용한 3대 Linux Subsystems 심층 해설 (GPIO · ALSA · Input/`uinput`)

과제 슬라이드의 두 번째 가점 포인트인 **“미리 구현된 Linux Subsystems을 이용하여 어플리케이션 작성”**에 해당하는 내용이다. W12 수업에서 카메라를 위해 V4L2 서브시스템(`/dev/video0`)을 사용했듯이, 우리 프로젝트는 목적에 맞는 **3가지 리눅스 커널 서브시스템**을 조합했다.

---

### 5-1. 서브시스템 ①: Linux GPIO Subsystem (`gpiolib` & `/dev/gpiochip0`)

LED 출력은 직접 만든 `mygpio_output.ko`를 썼지만, **버튼 입력(GPIO17)**은 리눅스 표준 **GPIO v2 캐릭터 디바이스 서브시스템(`/dev/gpiochip0`)**과 사용자 공간 공식 바인딩인 **`gpiod`(`libgpiod`)**를 사용했다.

```text
[푸시 버튼 GPIO17] ──(하드웨어 인터럽트)──▶ [BCM2711 pinctrl 드라이버]
                                              │
                                              ▼
                                    [커널 gpiolib 서브시스템]
                                    - 내부 풀다운(Bias) 설정
                                    - 커널 타이머 디바운스 (40ms)
                                    - 에지 이벤트 타임스탬프 큐
                                              │ (/dev/gpiochip0)
                                              ▼
                                    [mygpio.py: gpiod.request_lines()]
                                    - wait_edge_events() / read_edge_events()
```

**커널 GPIO 서브시스템을 써서 얻는 핵심 이점 3가지**:
1. **내부 풀다운 저항 제어 (`Bias.PULL_DOWN`)**: BCM2711의 풀업/풀다운 레지스터(`GPIO_PUP_PDN_CNTRL_REGx`)를 커널 `pinctrl` 드라이버가 안전하게 설정해 준다.
2. **커널 수준 디바운싱 (`debounce_period=40ms`)**: 사용자 공간에서 `sleep`으로 어설프게 채터링을 걸러내지 않고, 커널 내부 타이머가 40ms 동안 안정된 신호 변화만 이벤트로 확정해 올려 준다.
3. **인터럽트 기반 에지 대기 (`wait_edge_events`)**: 무한 루프로 레지스터를 계속 읽으며 CPU를 낭비하지 않고, 커널이 하드웨어 인터럽트를 받아 깨워 줄 때까지 백그라운드 스레드(`_event_loop`)가 대기한다. `timeout=0.1`초마다 잠깐 깨어나 `stop_event`만 확인하므로 `cleanup()` 호출 시 0.1초 이내에 스레드가 깔끔하게 종료된다.

---

### 5-2. 서브시스템 ②: Linux Sound Subsystem — ALSA (`snd-usb-audio` & PCM)

외부 주변기기로 연결한 **USB 마이크**의 음성을 받아오는 과정은 리눅스 표준 사운드 아키텍처인 **ALSA(Advanced Linux Sound Architecture)** 서브시스템이 담당한다.

```text
[USB 마이크]
   │ (USB 등시성 전송: Isochronous Transfer)
   ▼
[커널 USB Audio 드라이버 (snd-usb-audio)]
   │
   ▼
[커널 ALSA PCM 서브시스템 (/dev/snd/pcmC*D*c)]
   │  링 버퍼(buffer-time=100ms)에 주기(period-time=20ms)마다 샘플 축적
   ▼
[사용자 공간 ALSA lib (plughw:CARD=Device,DEV=0)]
   │  하드웨어 포맷이 달라도 16kHz · 모노 · S16_LE로 자동 변환(plug 플러그인)
   ▼
[arecord 프로세스 (audio.py)] ──▶ command.pcm (원시 PCM) ──▶ command.wav (WAV 헤더 결합)
```

[audio.py](./audio.py)에 담긴 ALSA 및 오디오 처리의 핵심 설계 포인트는 다음 5가지다.

1. **왜 `hw:` 대신 `plughw:CARD=Device,DEV=0`을 쓰는가?**  
   저가형 USB 마이크는 하드웨어 자체적으로 44.1 kHz나 48 kHz만 지원하는 경우가 많다. `plughw`를 지정하면 ALSA의 `plug` 계층이 중간에서 음성 인식 모델이 요구하는 **16,000 Hz, 1채널(모노), 부호 있는 16비트 리틀엔디언(`S16_LE`, 초당 32,000바이트)**으로 자동 리샘플링·변환해 준다.
2. **짧은 버퍼 설정 (`--period-time=20000`, `--buffer-time=100000`)**:  
   오디오 인터럽트 주기를 20ms, 전체 링 버퍼를 100ms로 작게 잡았다. 덕분에 첫 음성 데이터가 파일에 나타나는 지연이 약 80ms 수준으로 빨라지고, 실시간 스트리밍(`live_speech.py`)에서도 40ms 단위로 막힘없이 데이터를 읽을 수 있다.
3. **왜 처음부터 WAV(`-t wav`)로 녹음하지 않고 Raw PCM(`-t raw`)으로 받을까?**  
   사용자가 버튼을 떼면 `stop_recording()`이 `arecord`에 `SIGINT`(`Ctrl+C`와 동일)를 보내 녹음을 끊는다. 이때 `-t wav`를 쓰면 강제 중단 과정에서 파일 맨 앞의 WAV 크기 헤더가 덜 써진 채 끝나 파일이 깨질 수 있다. 또한 보드에서 `SIGINT`로 멈추면 `arecord`가 `Interrupted system call`과 함께 종료 코드 `1`을 내기도 한다.
   - 그래서 **녹음은 헤더가 없는 순수 데이터(`-t raw`)로 안전하게 저장**하고,
   - `LC_ALL=C`로 영문 메시지를 고정한 뒤 `status == -SIGINT` 또는 `Interrupted system call`을 동반한 종료 코드 `1`을 정상 종료(`0`)로 처리하며,
   - 녹음이 끝난 뒤 Python의 **`pcm_to_wave()`**가 바이트 수(비어 있거나 2바이트 짝이 안 맞는 홀수 바이트면 거절)를 확인하고 표준 `wave` 모듈로 완전한 WAV 헤더를 붙인다.
4. **오디오 품질 검사 (`read_recording()`)**:  
   인식기에 넣기 전 공통 함수 `read_recording()`이 세 가지를 검사한다.
   - **최소 길이 검사 (`MIN_RECORDING_SECONDS = 0.125`)**: 0.125초 미만의 너무 짧은 버튼 터치는 무시한다.
   - **클리핑(포화) 경고**: 16비트 정수의 양 끝값(`-32768` 또는 `32767`)에 도달한 샘플이 1% 이상이면 마이크에 너무 가까이 크게 말해 소리가 찢어졌다는 뜻이므로 `Audio clipped` 경고를 로그에 띄운다.
   - **무음 검사 (`MIN_RMS = 0.003`)**: 샘플을 `-1.0 ~ 1.0` 실수로 바꾼 뒤 실효값($\text{RMS} = \sqrt{\text{평균}(x^2)}$)이 `0.003`보다 작으면 말을 하지 않은 무음으로 보고 빈 데이터를 반환해 불필요한 STT/API 호출을 막는다.

---

### 5-3. 서브시스템 ③: Linux Input Subsystem & `uinput` (`/dev/uinput`)

음성 인식 결과(예: `12`쪽, `NEXT`)를 별도의 프로그램 개조 없이 일반 PDF 뷰어(`mupdf-gl`)에 전달하기 위해 **Linux Input 서브시스템의 `uinput`(User-level input) 드라이버**를 사용했다.

```text
[keyboard.py (python-evdev UInput)]
   │  /dev/uinput 열기 → 가상 장치 "Team8 Voice Remote" 등록
   │  write(EV_KEY, code, 1/0) + syn()
   ▼
[커널 uinput 드라이버 & Input Core 서브시스템]
   │  물리 USB 키보드와 똑같은 /dev/input/eventX 노드 생성
   ▼
[udev (ID_INPUT_KEYBOARD 인식) → libinput / 그래픽 세션(Wayland·XWayland)]
   │  현재 포커스된 창으로 키보드 이벤트 라우팅
   ▼
[mupdf-gl 창] ──▶ '1', '2', 'g' 입력 수신 ──▶ 12페이지로 즉시 이동!
```

[keyboard.py](./keyboard.py)의 동작 원리:
1. **가상 키보드 생성 (`__enter__`)**:
   - `self.device = UInput(name="Team8 Voice Remote")`가 내부적으로 `/dev/uinput`을 열고 `ioctl`(`UI_SET_EVBIT`, `UI_SET_KEYBIT`, `UI_DEV_SETUP`, `UI_DEV_CREATE`)을 호출해 커널에 새 키보드를 등록한다.
   - 등록 직후 `time.sleep(1)`을 한 번 두어 데스크톱 환경(`udev`와 디스플레이 서버)이 새로 꽂힌 가상 키보드를 인식할 시간을 준다(이후 명령마다 재사용하므로 지연이 없다).
2. **키 누름·뗌과 `SYN_REPORT` 패킷 경계 (`tap()`)**:
   ```python
   def tap(self, code):
       self.device.write(key.EV_KEY, code, 1)  # 1 = Key Press (누름)
       self.device.syn()                       # EV_SYN / SYN_REPORT (이벤트 묶음 전송 확정)
       self.device.write(key.EV_KEY, code, 0)  # 0 = Key Release (뗌)
       self.device.syn()
   ```
   리눅스 Input 서브시스템에서 키 이벤트는 `write()`만 했다고 바로 반영되지 않고, 반드시 **`syn()`(`EV_SYN`, `SYN_REPORT`)**을 보내야 “하나의 입력 상태 변화가 끝났다”고 커널과 상위 창 시스템에 보고된다.
3. **MuPDF 단축키 매핑 (`send_page`, `step_page`)**:
   - 지정 페이지 이동(`send_page(12)`): 숫자를 문자 단위로 쪼개 `KEY_1` → `KEY_2` → `KEY_G`를 순서대로 `tap()`한다(`mupdf-gl`에서 `12g`는 12쪽 이동 단축키).
   - 한 장 이동(`step_page`): `"NEXT"`면 `KEY_PAGEDOWN`, `"PREVIOUS"`면 `KEY_PAGEUP`을 `tap()`한다.
4. **자동 창 포커스 복구 (`focus_pdf()`)**:
   - 바탕화면 테스트 창(`desktop/control.py`)에서 실행할 때는 사용자가 테스트 창 버튼을 클릭하느라 PDF 창이 포커스를 잃을 수 있다.
   - 환경 변수 `VOICE_PDF_WINDOW`가 설정되어 있으면 키를 보내기 직전에 `xdotool`로 창 제목(`test-slides.pdf - ...`)과 현재 포커스를 확인하고, 포커스가 다른 곳에 있으면 Wayland 창 제어 도구인 `wlrctl toplevel focus`로 PDF 창을 앞으로 가져온 뒤 키를 보낸다.

> **보너스: 리눅스 장치 권한 설정 (`udev`, `tmpfiles.d`, `modules-load.d`)**  
> 바탕화면 아이콘을 더블클릭할 때 매번 `sudo` 암호를 묻지 않도록, [README.md](./README.md)의 보드 설정에서는 리눅스 시스템 관리 표준을 활용했다.  
> - `/etc/modules-load.d/`: 부팅 시 `mygpio_output`, `uinput` 커널 모듈 자동 적재  
> - `/etc/tmpfiles.d/`: 주 번호 `340`, 부 번호 `0`, 그룹 `gpio`(`0660`) 권한으로 `/dev/mygpio_output` 자동 생성  
> - `/etc/udev/rules.d/`: `/dev/uinput`에 `input` 그룹 쓰기 권한(`0660`) 부여 (`team8` 계정을 `gpio`, `input` 그룹에 포함)

---

## 6. 음성 받아쓰기(STT) 모듈 분석 (`digits.py`, `audio.py`, `live_speech.py`)

`voice_remote.py`는 어떤 인식기를 쓰든 똑같이 `model.recognize(wav_path)` 메서드를 호출해 문자열 `text`를 받는다(덕 타이핑 구조). 실행 옵션에 따라 아래 3가지 인식기 중 하나가 선택된다.

### 6-1. `DigitRecognizer` — 오프라인 영어 숫자 전용 ([digits.py](./digits.py))
- **사용 시점**: `--language en --digits` (오프라인 숫자 모드)
- **핵심 원리 (Vosk 제한 어휘 문법)**:
  - 소형 영어 모델 `vosk-model-small-en-us-0.15`를 쓰되, 아무 영단어나 다 듣게 두지 않고 `KaldiRecognizer`에 **허용 어휘 목록(`self.grammar`)**을 JSON으로 넘긴다.
  - 허용 어휘: `["[unk]", "zero"~"nine", "zero zero"~"nine nine"]`
  - **왜 `"[unk]"`와 범위 밖 두 자리 숫자까지 문법에 넣었을까?** 만약 문법에 `1~30`만 넣어 두면 발표자가 `"forty"`나 엉뚱한 잡담을 했을 때도 모델이 억지로 가장 비슷한 유효 숫자(`"four"` 등)에 끼워 맞춰 오작동한다! `"[unk]"`(알 수 없는 단어)와 모든 숫자 쌍을 열어 두어야 엉뚱한 말을 `"[unk]"`로 걸러내고, `"four zero"`(40)도 있는 그대로 들은 뒤 뒤쪽 범위 검사(`1 <= page <= 30`)에서 정확히 거절할 수 있다.

### 6-2. `SpeechRecognizer` — 다국어 문장 인식기 ([audio.py](./audio.py) 후반부)
- **사용 시점**: 한국어·영어 일반 문장 및 자연어 모드 (`--stream`이 아닐 때)
- **2가지 모델 자동 지원**:
  1. **SenseVoiceSmall (`model/sensevoice-ko/model.int8.onnx`)**: `download-model.sh`가 기본으로 내려받는 다국어 오프라인 모델이다. `OfflineRecognizer.from_sense_voice(..., language="ko" 또는 "en", use_itn=False)`로 한국어와 영어를 모두 빠르고 정확하게 받아쓴다. (실측 결과 4스레드 설정 시 속도 손실 없이 약 0.8초대로 단축되어 자연어 모드에서는 기본 4스레드 사용)
  2. **Streaming Zipformer 호환 백업**: 이전 한국어 Zipformer 모델 폴더를 `--model-dir`로 지정한 경우에도 동작하도록 `OnlineRecognizer.from_transducer()` 경로와 1~99쪽 핫워드 힌트 생성(`write_page_hints()`)이 함께 유지되어 있다.

### 6-3. `LiveEnglishRecognizer` — 누르는 동안 미리 받아쓰기 ([live_speech.py](./live_speech.py))
- **사용 시점**: 빠른 영어 모드 (`--language en --natural gemma|kev --stream`)
- **어떻게 시간을 절반으로 줄였을까?**
  - 일반 모드는 **버튼을 뗀 뒤에야** 2~4초 분량의 녹음 전체를 모델에 넣어 받아쓴다.
  - 반면 `LiveEnglishRecognizer`는 버튼을 누르자마자(`model.start(path)`) 별도 스레드가 뜨고, `arecord`가 `command.pcm` 파일 끝에 데이터를 덧붙이는 동안 **40ms 분량(`16000 × 2 × 0.04 = 1,280`바이트)씩 실시간으로 뒤따라 읽으며** Vosk `AcceptWaveform()`에 미리 먹여 둔다.
  - 발표자가 손을 떼고 `stop_recording()`이 끝나면 남은 마지막 조각만 마저 읽고 즉시 텍스트를 완성하므로, 버튼을 뗀 뒤 화면 전환까지 걸리는 중앙값이 **0.50초(Kev) ~ 0.72초(Gemma)**까지 줄어든다.

---

## 7. 명령어 해석과 자연어 판단 구조 (`page_command.py`, `decision_*.py`)

받아쓴 문자열 `text`는 [decision_client.py](./decision_client.py)의 `get_command(text, args)`로 들어가 최종 명령(`1`~`pages` 정수, `"NEXT"`, `"PREVIOUS"`, 또는 무동작 `None`)이 된다.

```mermaid
flowchart LR
    T["받아쓴 문장 (text)"] --> G{"get_command()"}
    G -->|"--slide-commands"| V["digits.py<br/>번호, NEXT, PREVIOUS"]
    G -->|"--digits"| D["digits.py<br/>parse_digit_page()<br/>('one two' → 12)"]
    G -->|"기본 (템플릿 모드)"| P["page_command.py<br/>Hassil + 한국어 숫자 파서<br/>('십이 페이지 보여줘' → 12)"]
    G -->|"--natural gemini"| J["gemini.py<br/>발표 PDF와 현재 쪽을 참고해 이동 선택"]
    G -->|"--natural kev / gemma"| S["decision_server.py (PC)<br/>Kev-4B / Gemma-4-E4B<br/>+ decision_pages.py 검증"]
```

### 경로 ①: 영어 숫자 합성 (`parse_digit_page` in [digits.py](./digits.py))
- 단어를 공백으로 나누어 1~4단어이고 첫 단어가 `"zero"`가 아니며 모든 단어가 `zero`~`nine`에 속할 때만 `page = page * 10 + digit`으로 계산한다.
- 예: `"one two"` → `0*10 + 1 = 1` → `1*10 + 2 = 12`. `"[unk]"`가 섞여 있으면 즉시 `None`을 반환한다.

### 경로 ②: Hassil 문장 템플릿 + 한국어 숫자 파서 ([page_command.py](./page_command.py))
- [intents/ko.yaml](./intents/ko.yaml)과 [intents/en.yaml](./intents/en.yaml)에 정의된 **Hassil** 문장 템플릿으로 `"십이 페이지 보여 주세요"`, `"Please take me to slide 12"` 같은 표현에서 페이지 슬롯을 뽑아낸다.
- **세심한 오작동 방지 처리**:
  - `SPLIT_DIGITS`: `"12 22"`나 `"3.5"`, `"-2"`처럼 숫자가 여러 개거나 소수·음수면 거절한다.
  - `DIRECTIONAL_KOREAN`: 한국어에서 방향을 뜻하는 `"이쪽으로 가줘"`가 `"이(2) 쪽으로 가줘"`(2페이지 이동!)로 오해되는 현상을 정규식으로 먼저 차단한다.
  - `korean_number()`: 한자어(`십이` → `12`, `이십이` → `22`, `백오` → `105`)와 고유어(`열두` → `12`, `스무` → `20`)는 물론, STT가 한글과 숫자를 섞어 적는 **`"열2"` → `12`** 같은 혼합 표기까지 처리한다.

### 경로 ③. Gemini가 발표 자료에서 목적지 고르기

[gemini.py](./gemini.py)의 `read_slides()`는 선택한 PDF에서 쪽마다 짧은 설명을 만든다. `Presentation.observe()`는 MuPDF 창 제목의 `3/15`에서 현재 3쪽을 읽는다. 같은 쪽을 계속 보고 있으면 기록을 추가하지 않는다.

예를 들어 버튼을 누르고 “아까 배선도 다시 보여 줘”라고 하면, `decide()`가 받아쓴 문장, 현재 쪽, 최근 본 쪽, PDF에서 추출한 쪽별 설명을 함께 보낸다. Gemini는 `NEXT`, `PREVIOUS`, PDF의 쪽 번호, `NONE` 중 하나를 고른다. Pi는 이 응답을 기존 가상 키보드가 받던 값으로 바꾼다. 그림만 있는 쪽은 발표자가 PDF 옆의 설명 파일에 한 줄을 적어 줄 수 있다.

### 경로 ④: 로컬 PC 연동 자연어 판단 — Kev / Gemma ([decision_server.py](./decision_server.py), [decision_pages.py](./decision_pages.py))
- **네트워크 연결 구조 ([start-pc.ps1](./start-pc.ps1))**:  
  메인 PC(GPU)에서 `llama-server.exe`로 **Kev-4B**(포트 18764)와 **Gemma 4 E4B**(포트 18763)를 띄우고, 앞단에 Flask 서버 `decision_server.py`(포트 18765)를 둔 뒤 `ssh -R 127.0.0.1:18765:127.0.0.1:18765` **SSH 역방향 포트 포워딩**으로 Pi와 연결한다. 덕분에 Pi는 방화벽 설정 없이 자기 자신의 `http://127.0.0.1:18765/classify`로 요청을 보내면 PC GPU의 응답을 받는다.
- **오작동(False Positive)을 막는 이중 안전장치**:
  1. **모델 출력 제약**:
     - **Kev**: 행동 선택 확률이 `0.80` 이상이면서 동시에 “지금 즉시 실행 요청인가(`execute`)” 점수가 `0.50` 이상일 때만 통과시킨다.
     - **Gemma**: 먼저 발화 의도(`speech_act`: `discussion`, `declined`, `deferred`, `ambiguous`, `unsupported`, `immediate_request`)를 분류하게 하고, GBNF 문법(`grammar`)으로 허용된 8가지 JSON 외에는 아예 출력하지 못하게 묶어 두었다.
  2. **페이지 번호 코드 직접 검증 (`validate_action` in [decision_pages.py](./decision_pages.py))**:  
     LLM에게 페이지 번호 숫자를 직접 생성하게 맡기지 않고, LLM은 오직 `NEXT` / `PREVIOUS` / `GOTO` / `NONE` 중 하나만 고른다. `GOTO`일 때 실제 페이지 번호는 `decision_pages.py`가 원문 텍스트에서 영어 수사·서수(`twelve`, `twelfth`, `last slide`), 아라비아 숫자, 한국어 수사를 직접 찾아 **딱 하나의 유효한 페이지 번호(`1 ~ page_count`)가 있고 `"three slides"`처럼 이동 장수를 뜻하는 표현(`refers_to_count`)이 아닐 때만** 최종 승인한다.

---

## 8. 실행 진입점과 바탕화면 테스트 창 (`desktop/`)

### 8-1. CLI 진입점 ([desktop/remote_cli.py](./desktop/remote_cli.py))
- `voice_remote.py`를 인자 없이 `.venv/bin/python voice_remote.py`로 실행하면 자동으로 `--pages 30 --language en --digits`(오프라인 영어 숫자 모드)로 동작해 시연이 간편하다.
- `signal.SIGTERM`에도 `default_int_handler`를 연결해 두어, 바탕화면 GUI 창에서 “음성 테스트 종료” 버튼을 눌러 `SIGTERM`을 보냈을 때도 `KeyboardInterrupt`가 발생하면서 `voice_remote.py`의 `finally`(`GPIO.cleanup()`)가 빠짐없이 실행된다!
- 하드웨어 없이 부분 기능만 즉시 점검할 수 있는 3가지 단독 테스트 플래그도 제공한다:
  - `--parse "문장"`: 음성 녹음 없이 명령 해석기만 단독 확인
  - `--recognize-wav 파일.wav`: 마이크 없이 저장된 WAV로 STT + 명령 해석 확인
  - `--send-page 12`: 가상 키보드만으로 열린 PDF 뷰어가 12쪽으로 이동하는지 확인

### 8-2. GTK3 바탕화면 테스트 앱 ([desktop/control.py](./desktop/control.py), [desktop/run-tests.sh](./desktop/run-tests.sh))
Pi 바탕화면의 **Voice Remote Test** 아이콘을 누르면 열리는 그래픽 도구다.
1. **LED 2초 켜기**: `run-tests.sh led`를 실행해 GPIO18에 `HIGH`를 쓰고 `read_output(18)`로 `1`이 읽히는지 확인한 뒤, 2초 후 `LOW`를 쓰고 `0`이 읽히는지(`ON 1, OFF 0`) 커널 드라이버 왕복 동작을 검증한다.
2. **12쪽 이동 테스트**: 30쪽짜리 `test-slides.pdf`를 `mupdf-gl` 1쪽으로 자동 실행·배치한 뒤, `--send-page 12`로 가상 키보드 입력을 보내고 `xdotool getwindowname`으로 실제 창 제목이 `test-slides.pdf - 12/30`으로 바뀌었는지 자동 판정한다.
3. **음성 테스트 시작/종료**: 드롭다운에서 9가지 음성 모드 중 하나를 골라 실행하며, `voice_remote.py`의 표준 출력을 실시간으로 읽어 상태 안내와 이동 전후 실제 MuPDF 페이지 확인 결과, 버튼 해제 후 소요 시간을 화면에 표시한다.

---

## 9. 발표 및 질의응답(Q&A) 핵심 정리

발표나 시연 질의응답에서 교수님·조교님이 물어보기 좋은 핵심 질문 5가지와 답변 요점이다.

### Q1. 수업에서 배운 `mygpio.py`와 커널 드라이버에서 무엇을 직접 확장했나요?
- **커널 드라이버 (`driver/mygpio_output.c`)**: W10 실습 드라이버는 `.write`로 출력만 가능했습니다. 여기에 BCM2711의 **Pin Level 레지스터(`GPLEV0`, 오프셋 `0x34`)**를 `readl()`로 읽어 선택한 핀의 비트를 마스킹한 뒤 `copy_to_user()`로 `'1'` 또는 `'0'`을 반환하는 **`.read = mygpio_read` file operation을 직접 구현**했습니다.
- **라이브러리 (`mygpio.py`)**: W11 콜백 라이브러리에 양방향 에지 상수 **`GPIO.BOTH`**와 커널 `.read()`를 호출하는 **`read_output(pin)`**을 추가했고, 초기화 중 오류 발생 시 파일 디스크립터와 라인 요청이 새지 않도록 예외 처리를 보강했습니다.

### Q2. 이 프로젝트에서 사용한 Linux Subsystems는 무엇이고 각각 왜 썼나요?
총 3가지 리눅스 표준 서브시스템을 사용했습니다.
1. **GPIO 서브시스템 (`/dev/gpiochip0` + `libgpiod`)**: 버튼 입력에 내부 풀다운 저항과 커널 40ms 디바운싱, 하드웨어 인터럽트 기반 양방향 에지 감지를 안정적으로 적용하기 위해 사용했습니다.
2. **ALSA 사운드 서브시스템 (`snd-usb-audio` + `arecord`)**: 저가형 USB 마이크 입력을 `plughw` 플러그인으로 16kHz 16비트 모노 PCM으로 자동 변환해 캡처하기 위해 사용했습니다.
3. **Input / `uinput` 서브시스템 (`/dev/uinput` + `python-evdev`)**: PDF 뷰어 프로그램을 따로 수정하지 않고도 커널에 가상 키보드를 등록해 `EV_KEY`와 `SYN_REPORT` 이벤트를 주입함으로써 일반 단축키(`12g`, `PageDown`, `PageUp`)로 슬라이드를 제어하기 위해 사용했습니다.

### Q3. 왜 버튼 콜백 함수 안에서 바로 녹음·인식을 하지 않고 `button_down` 변수만 바꾸나요?
- `mygpio.py`의 `add_event_detect()`는 별도 백그라운드 스레드에서 에지 이벤트를 읽어 콜백을 호출합니다.
- 콜백 안에서 시간이 오래 걸리는 녹음 대기나 음성 인식을 수행하면 버튼을 떼는 하강 에지 처리가 지연되거나 스레드 충돌이 생길 수 있습니다. 그래서 W11 콜백 실습 패턴 그대로 콜백은 전역 상태 `button_down`만 즉시 갱신하고, 녹음 시작·종료와 인식은 `run_remote()` 메인 루프가 순서대로 전담합니다.

### Q4. 왜 녹음할 때 WAV가 아니라 Raw PCM으로 저장하고, 버튼을 뗀 뒤 0.2초를 더 기다리나요?
- 버튼을 떼는 순간 `arecord`에 `SIGINT`를 보내 강제 종료하는데, WAV 형식으로 직접 녹음하면 중단 시점에 헤더의 파일 길이 갱신이 불완전해질 수 있습니다. 그래서 헤더 없는 원시 PCM(`-t raw`)으로 먼저 안전하게 받고 종료 후 Python `wave` 모듈로 정확한 헤더를 붙입니다.
- 또한 발표자가 마지막 글자를 발음하자마자 손을 떼더라도 ALSA 버퍼에 들어오던 끝음절이 잘리지 않도록, LED는 즉시 끄되 오디오는 `0.2`초 더 수집한 뒤 종료합니다.

### Q5. 발표 중 일상적인 설명을 했는데 슬라이드가 멋대로 넘어가면 어떻게 하나요?
- 모든 모드에 다단계 방어 장치가 있습니다.
  1. **오디오 단계**: 0.125초 미만의 짧은 터치, 5초 초과 녹음, RMS `0.003` 미만의 무음은 아예 명령 해석으로 넘기지 않습니다.
  2. **오프라인 숫자 모드**: Vosk 문법에 `"[unk]"`를 포함해 숫자 외 단어가 하나라도 섞이면 기각하고, `1 ~ 총 페이지` 범위를 검사합니다.
  3. **자연어 모드**: 발표 설명·인용·부정·모호한 발화는 `NONE`으로 분류하며, 특히 PC 연동 모드에서는 LLM이 임의의 숫자를 지어내지 못하도록 `decision_pages.py`가 실제 발화 텍스트에서 페이지 번호 유무와 범위를 한 번 더 검증합니다.
