# 말한 페이지로 이동하는 음성 발표 리모컨

현재 Windows 작업본에는 **원음 Gemini Decisions 도구 선택 + 발표 타이머**를 구현했다.
기존 Pi 배포본과 구분해야 한다. 최초 Pi API 시험은 합성 WAV 6개 중 3개 정답이었고,
입력 문맥 수정 후 같은 6개 전체 경로는 4개 정답이다. 기본 신뢰도 기준을 적용하면 정답도 추가로
차단되어 3/6이다. 정확도 검증이 남아 기존 Pi 프로그램은 교체하지 않았다.
1차 문맥 텍스트를 완전히 뺀 전체 시험은 3/6으로 떨어져, 현재는 짧은 작업 설명을 포함하는 구성을 유지한다.
**1초 중단 기준은 사용자 지시로 해제했으며 지연은 측정값으로 보고한다.**
11월 28일 같은 6개를 실제 Pi STT 후 두 단계 Decisions로 처리해도 정답은 4/6이었고,
전체 중앙값은 원음 0.952초에서 STT 경유 1.724초가 됐다. 이는 별도 비교이며 기본 경로는 바꾸지 않았다.
[최신 인수인계](../HANDOFF.md)와 [시험 기록](../experiments/audio-command/results/tool-context-full-smoke.jsonl)을 먼저 확인한다.

Pi 4B에서 버튼을 누르고 “one two”라고 말한 뒤 떼면, 같은 Pi의 `mupdf-gl`에 `12g`를 보낸다. USB 마이크 녹음은 ALSA `arecord`를 사용한다. 녹음 중에는 LED가 켜지고, 앱은 팀이 확장한 GPIO 드라이버의 `.read()`로 LED 핀 레벨을 확인한다.

처음에는 [W11 버튼 예제](../labs/w11/ex4/button_callback.py)와 [voice_remote.py](./voice_remote.py)의 `run_remote()`를 나란히 읽으면 된다. 가상 키보드는 [python-evdev 공식 입력 예제](https://python-evdev.readthedocs.io/en/latest/tutorial.html#injecting-input)를 응용했다. [버튼을 누른 뒤 한 단계씩 따라가는 코드 가이드](./CODE_GUIDE.md)

## 구현 순서와 확인 기준

1. 가상 키보드로 뷰어에 `12g`를 보낸다. `2쪽`, `십이 쪽`, `이십이 쪽`의 번호 해석과 범위 검사를 별도로 확인한다.
2. W10 `mygpio_output.c`에 `GPLEV0`를 읽는 `.read()`를 추가한다. W11 `mygpio.py`의 이벤트 처리에 `BOTH`를 추가하고, 버튼과 LED를 연결한다.
3. 버튼을 눌러 `arecord`의 첫 PCM이 들어오면 LED를 켠다. 버튼을 떼면 LED를 끄고 끝음절을 위해 최대 0.2초 더 받은 뒤 WAV 헤더를 붙인다. 숫자 모드는 Vosk에 영어 숫자 단어의 조합과 `[unk]`를 넘긴다. 숫자 단어만 들어 있는 결과에서 페이지를 계산한다. 짧은 입력, 무음, 5초 제한에 도달한 녹음과 범위 밖 페이지는 건너뛴다. 입력이 포화되면 실행 로그에 `Audio clipped`가 표시된다.
4. 2·12·22쪽을 각 5회 시험하고, 성공 횟수와 버튼을 뗀 뒤 화면이 바뀌기까지의 시간을 기록한다. 프로그램 로그의 지연은 버튼 이벤트부터 키 전송까지다.

## 장비와 실행

### 발표 전 USB 마이크 점검

팀 Pi에서 아래 명령을 실행한다. 처음 1초는 조용히 있다가 말하기 안내가 나오면 실제 발표 거리에서 한 문장을 말한다.

```bash
cd ~/Project/voice-remote
.venv/bin/python mic_check.py
```

팀이 수정한 USB 오디오 드라이버는 팀 마이크(USB ID `08bb:2902`)의 녹음이 시작될 때 카운터를 초기화한다. USB 패킷에서 첫 5초간 16비트 모노 샘플의 절댓값 중 최대값, 디지털 양 끝값(-32768 또는 32767)에 닿은 개수, 전체 개수를 센다. 한 번의 ALSA 컨트롤 읽기로 세 값을 함께 가져온다. W12에서 카메라 드라이버가 픽셀의 밝기를 계산한 것처럼, 여기서는 음성 인식용 16kHz로 변환되기 전의 마이크 입력을 측정한다. 측정 코드는 [커널 패치](driver/usb-mic-check.patch), 결과 표시와 게인 조절은 [점검 프로그램](mic_check.py)에 있다.

점검은 자동 증폭을 끄고 마이크가 지원하는 48kHz로 한 번에 5초씩 최대 세 번 측정한다. 처음 1초의 배경 소음과 이후 입력을 20ms 구간으로 비교해 말소리로 보이는 구간을 고른다. 큰 말소리는 약 -6 dBFS를 목표로 하며, -9~-3 dBFS 경계 부근에서는 마이크 조절 단위의 절반만큼 여유를 둔다. 가장 큰 순간 소리의 여유도 보고 게인을 얼마나 올릴지 제한한다. 잘린 음성 샘플 비율이 0.1% 이상이면 게인을 낮춰 다시 측정한다. 보정에 실패하거나 중간에 취소하면 시작 게인으로 복원하고 읽어서 확인한다. 각 측정은 같은 거리와 목소리로 진행한다.

보드에서 측정값을 직접 확인할 때는 `amixer -c Device cget "iface=PCM,name=Mic Check Stats,device=0"`를 실행한다. 해당 마이크의 다음 녹음이 시작되면 측정값이 초기화되므로, 음성 리모컨을 쓰기 전에 점검한다.

수업의 BCM 번호를 사용한다. 버튼은 GPIO17(물리 11번 핀)과 3.3 V에 연결하고, 입력은 내부 풀다운을 사용한다. 녹음 준비 표시용 LED는 GPIO18(물리 12번 핀)과 GND 사이에, 발표 타이머 마감 경고용 여분 LED는 GPIO23(물리 16번 핀, `--timer-led-pin` 또는 `VOICE_TIMER_LED_PIN`으로 변경 가능)과 GND 사이에 각각 220 Ω 저항을 직렬로 넣는다. USB 마이크를 꽂고 발표 화면은 Pi에 연결한다.

버튼 1개(GPIO17)는 커널 `/dev/gpiochip0` 에지 타임스탬프(`timestamp_ns`)를 이용해 **3단 조작**으로 동작한다:
- **짧게 1번 클릭 (< 250ms)**: 무음으로 다음 슬라이드(`NEXT`) 이동 (220ms 더블클릭 확인 후 즉시 전송)
- **빠르게 2번 더블클릭 (220ms 이내)**: 무음으로 이전 슬라이드(`PREVIOUS`) 이동
- **길게 누르기 (≥ 250ms 유지)**: PTT 음성 녹음 진입 — USB 마이크의 새 캡처 회차(`capture_seq`)에서 첫 PCM 패킷이 도착하면 GPIO18 LED가 켜지고, 버튼을 떼면 20ms 구간 에너지(`active_windows`)와 포화 구간(`clip_windows`)을 확인한 뒤 백그라운드 음성 워커가 명령을 처리한다(무음이면 API 호출을 생략하고, 판단 중 버튼으로 페이지를 옮기면 이전 음성 페이지 이동은 취소한다).

발표 타이머용 GPIO23 LED는 테스트 창(`control.py`, 또는 단독 CLI의 `TimerLedController`)이 배타적으로 소유하며(`-EBUSY` 중복 점유 방지), 커널 `mygpio_output.ko`의 `SET_TIMER_MS`(`hrtimer`, 남은 시간 ms 전달)로 마감 1분 전(2Hz 점멸)과 종료 시각(8Hz 5초 점멸 후 소등)을 예약한다. 음성 테스트 프로세스를 종료하거나 앱이 바빠도 커널 타이머가 예약된 시각에 마감 점멸을 구동한다.

team8 Pi 바탕화면의 **MuPDF**를 열면 PDF 파일을 고를 수 있다. 파란 마이크 아이콘 **Voice Remote Test**에는 **LED 2초 켜기**, **12쪽 이동 테스트**, **음성 테스트 시작** 버튼이 있다. 버튼을 누르면 테스트가 바로 시작되고 상태와 실행 로그가 같은 창에 표시된다. 12쪽 이동 테스트는 샘플 PDF의 1쪽을 연 후 가상 키보드로 12쪽을 요청하고 MuPDF가 표시한 쪽수를 확인한다. 음성 테스트는 같은 버튼으로 종료한다.

오프라인 테스트는 **영어 숫자만**을 선택한다. 버튼을 누르고 LED가 켜지면 한 자리씩 말한 뒤 버튼을 뗀다. 2쪽은 `two`, 12쪽은 `one two`, 22쪽은 `two two`, 30쪽은 `three zero`다. **한국어 문장**과 **영어 문장**을 선택하면 이전 SenseVoiceSmall과 Hassil 방식도 시험할 수 있다.

### Pi 단독 로컬판

바탕화면 **Voice Remote Local**에서 발표 PDF를 고르고 **음성 테스트 시작**을 누른다. 기본 모드는 **시연 · 영어 번호 / next / previous**다. 버튼을 누르고 LED가 켜지면 12쪽은 `one two` 또는 `twelve`, 한 장 앞으로는 `next`, 한 장 뒤로는 `previous`라고 말하고 버튼을 뗀다. Pi의 영어 Vosk 모델이 숫자와 두 명령을 듣는다. [digits.py](./digits.py)가 이를 쪽 번호나 키 동작으로 바꾸고, 열린 PDF의 쪽수 범위를 확인한다. 시연 모드는 별칭 파일 없이 쓸 수 있다.

로컬 창의 **한국어 · 제목과 별칭**을 선택하면 기존 SenseVoice와 [local_commands.py](./local_commands.py)를 사용한다. 이 모드에서는 “다음 장”, “첫 페이지”, “12쪽으로”, “방금 보던 쪽 다시 보여 줘”처럼 말한다. W10 자료에서 “가상 주소 보여 줘”는 13쪽으로 간다. **Voice Remote Test**는 Gemini판의 기존 실행 아이콘이다.

자기 발표 자료는 각 쪽에서 처음 추출된 텍스트 줄을 제목으로 쓴다. 영어 제목을 한국어로 부르거나 그림뿐인 장에 이름을 붙이려면 PDF와 같은 폴더에 `발표.pdf.commands.txt`를 만든다. 예를 들어 `4 회로도 | 버튼 배선`이라고 적으면 “회로도 보여 줘”와 “버튼 배선”이 4쪽으로 간다. 여러 쪽에 같은 이름이 있으면 이동을 건너뛴다. 제목에서 따온 짧은 명령에 맞춘 방식이다. [W10 별칭 예시](./desktop/W10_Device_Driver.pdf.commands.txt)

### 원음 Gemini 도구 모드 (현재 작업본, 시험 중)

이 작업본을 실행하면 **Voice Remote Test → Gemini · 한국어 음성 도구**가 원음 모드다.
발표 PDF를 고르고 음성 테스트를 시작한 다음 MuPDF 창에 초점을 둔다. 버튼을 누르는 동안
녹음하고 떼면 원음 WAV를 Gemini Decisions에 보낸다. STT 모델은 생성하지 않는다.

1. 1차에는 첨부 발화를 분류하라는 짧은 설명, 원음, 도구 14개와 선택 기준만 보낸다.
   PDF 텍스트·현재 쪽·타이머 상태·분/초 선택지는 포함하지 않는다.
2. 다음/이전/첫/마지막 쪽, 전체화면 **전환**, 확대/축소, 타이머 시작/일시정지/조회/초기화는 바로 실행한다.
3. 자료 찾기는 같은 원음과 문서명·현재/최근 쪽을 보내고, 쪽별 발췌문이 붙은 페이지 후보 중에서 고른다.
   지금은 254쪽까지만 지원한다. 큰 자료 검색 색인은 아직 없다.
4. 시간 설정은 같은 원음과 현재 타이머 상태·설정 시간·남은 시간만 보낸다.
   설정/설정 후 시작, 분(0~120), 초(0~59)를 독립 질문으로 고르고 전체 시간이 1초~120분인지 검사한다.

타이머는 별도 스레드에서 남은/경과 시간을 창에 표시한다. 3·2·1분 전과 종료 이벤트를 기록하고,
마지막 1분은 LED가 천천히, 종료 후 5초는 빠르게 점멸한다. 녹음 중에는 LED가 계속 켜진다.
타이머를 조작하거나 남은 시간을 조회하면 오른쪽 위에 약 4초간 알림이 뜬다.
3·2·1분 알림, 시간 종료, 미사용 자동 초기화에도 같은 알림이 뜬다.
API 응답 대기 중에도 시간과 LED 갱신은 진행된다. 앱 종료 시 타이머와 LED가 종료되며 복원 기능은 없다.
10분 동안 멈춰 있거나 종료 상태면 초기화한다. 시작을 반복 요청해도 일시정지로 뒤집히지 않는다.

MuPDF 페이지/초점이나 타이머 상태가 요청 도중 바뀌면 해당 실행을 취소한다. 기본 신뢰도 기준은
0.8이며 낮은 응답은 거절한다. 이 정책은 오작동 억제용이고 모델 인식 개선이 아니다. 초기 6개 기록에서는
유효한 요청까지 모두 차단하므로, 현재를 시연 가능한 정확도로 간주하지 않는다.

```bash
# 활성 MuPDF에서 원음 모드 시작
.venv/bin/python voice_remote.py --natural gemini
# 저장된 WAV 판단만 출력 (키 전송/타이머 실행 없음)
.venv/bin/python voice_remote.py --natural gemini --recognize-wav sample.wav
# 이전 STT Gemini 모드
.venv/bin/python voice_remote.py --natural gemini-text
```

테스트 창의 **API 키 설정**에서 Gemini와 OpenRouter(Jev) 키를 입력하고 저장한다.
키는 Pi의 `~/.config/voice-remote/`에 저장되며, 앱을 다시 열어도 사용할 수 있다.
Jev 모드의 PDF 내용 찾기에는 Gemini 키도 사용한다.
`--parse`는 텍스트를 직접 주는 개발 점검용이고 실제 원음 처리 경로가 아니다.
`--decision-min-confidence`로 기준을 조정할 수 있으나 낮추면 잘못된 도구가 실행될 수 있다.
`ToolResult` 로그에 도구·실행 여부·단계별 API 시간·버튼을 뗀 뒤 실행까지 시간을 기록한다.
원음은 임시 파일로 저장되며 Google API로 전송된다.

자료 발췌문은 시작할 때 `pdftotext`로 쪽마다 앞 220자를 뽑는다. 그림 위주의 장은 PDF 옆의
`발표.pdf.notes.txt`에 `4 버튼과 LED 배선 회로도`처럼 쪽 번호와 설명을 추가할 수 있다.
현재/최근 쪽은 MuPDF 창 제목을 0.5초마다 관찰한다.
[Google Decisions API](https://aistudio.google.com/docs/decisions-api)

Pi가 녹음, 로컬 음성 인식, PDF와 타이머 조작을 맡는다. Gemini와 Jev를 선택하면
Pi에서 Google 또는 OpenRouter API에 직접 접속한다. 기본 문장·영어 숫자 모드는 오프라인에서 동작한다.

프로젝트 루트에서 팀 보드용 GPIO 드라이버와 USB 오디오 모듈을 빌드한다. 결과는 `cross-compile/output/voice-remote/mygpio_output.ko` 및 `snd-usb-audio.ko`에 생성된다.

```powershell
wsl -d Ubuntu -u root -- bash ./cross-compile/build-team8.sh voice-remote
wsl -d Ubuntu -u root -- bash ./cross-compile/build-team8.sh mic-check
```

Pi에서 `voice-remote` 디렉터리로 이동한 뒤 Python 환경과 모델을 준비한다.

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
bash download-model.sh
```

team8 보드는 부팅할 때 드라이버를 불러오고 장치 권한을 설정한다. 바탕화면 테스트는 일반 사용자로 실행한다. 같은 OS를 새로 설치할 때만 아래 설정이 필요하다. `driver/mygpio_output.ko`는 실행 중인 커널 버전으로 빌드한 프로젝트 모듈을 사용한다. team8 계정은 `gpio`와 `input` 그룹에 속해 있다.

```bash
sudo install -D -m 0644 driver/mygpio_output.ko "/lib/modules/$(uname -r)/extra/mygpio_output.ko"
sudo depmod -a
printf '%s\n' mygpio_output uinput | sudo tee /etc/modules-load.d/team8-voice.conf
echo 'c /dev/mygpio_output 0660 root gpio - 340:0' | sudo tee /etc/tmpfiles.d/team8-voice.conf
echo 'SUBSYSTEM=="misc", KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/99-team8-voice.rules
sudo modprobe mygpio_output
sudo modprobe uinput
sudo systemd-tmpfiles --create /etc/tmpfiles.d/team8-voice.conf
sudo udevadm control --reload-rules
sudo udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput
```

`mupdf-gl`에서 PDF를 열고 `f`로 전체화면을 켠다. 파일이 30쪽이면 `--pages 30`을 사용한다. 보드에서 확인한 USB 마이크의 ALSA 이름은 기본값인 `plughw:CARD=Device,DEV=0`이다. 다른 장치는 `arecord -l`로 확인하고 `--alsa-device`로 지정한다.

```bash
.venv/bin/python voice_remote.py --pages 30 --language en --digits
```

앱을 실행한 뒤 PDF 창에 포커스를 두고 키보드를 영문 입력 상태로 둔다. 녹음 LED가 켜진 뒤 “one two”라고 말하고 버튼을 뗀다. 녹음 파일은 실행 중 임시 디렉터리에 생성되며, 앱 종료 시 정리된다.

## 개별 확인

```bash
# 번호 해석
.venv/bin/python voice_remote.py --language en --digits --pages 30 --parse 'one two'
.venv/bin/python voice_remote.py --pages 30 --parse '십이 페이지 보여 주세요'
.venv/bin/python voice_remote.py --language en --pages 30 --parse 'Please show me slide twelve'

# 저장된 WAV로 인식과 페이지 해석
.venv/bin/python voice_remote.py --language en --digits --pages 30 --recognize-wav sample.wav

# 포커스를 둔 PDF 뷰어로 12쪽 이동 전송
.venv/bin/python voice_remote.py --pages 30 --send-page 12
```

드라이버와 GPIO 라이브러리는 W10·W11 실습 소스에서 확장했다. [Linux uinput 예제](https://docs.kernel.org/input/uinput.html) · [ALSA arecord](https://github.com/alsa-project/alsa-utils) · [Vosk 제한 어휘 예제](https://github.com/alphacep/vosk-api/blob/master/python/example/test_words.py) · [sherpa-onnx SenseVoice 예제](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html) · [Hassil 문장 템플릿](https://github.com/OHF-Voice/hassil#sentence-templates) · [SlideCommander](https://github.com/mayer-doa-coder/Slide-Commander#7-voice-control)
