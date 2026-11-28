# STT + Jev 발표 도구 구현

2026-11-28. `PLAN-codex.md`의 핵심 경로를 구현했다.

- SenseVoice 한국어 ITN → 숫자/시간 후보 추출 → Jev 한 요청 → 기존 실행기.
- 다음/이전/첫/마지막, 번호 이동, 전체화면, 확대/축소, 타이머 지원.
- 내용 찾기와 전체 페이지 제목 전송은 제외했다.
- confidence는 기록하며 일괄 차단하지 않는다. 필요한 후보와 실제 범위만 확인한다.
- `2분`을 120초로 계산하므로 분·초를 각각 모델에게 묻지 않는다.
- `열2`, `스무 한 분`, `페이 지`, `1분5초`, `한 시간 반`, 정정된 시간 후보를 처리한다.

실험 후 실행 모드 연결을 위해 핵심 코드는 본편의
[`text_candidates.py`](../../voice-remote/text_candidates.py),
[`text_decisions.py`](../../voice-remote/text_decisions.py)로 옮겼다.
`audio.SpeechRecognizer`에 선택적인 `use_itn` 인자를 추가했다. 기존 호출의 기본값은 유지한다.

## 결과

실제 Pi 4B, 기존 SenseVoiceSmall CPU 4스레드, OpenRouter Jev를 사용했다.
한국어 합성 WAV를 실제로 받아썼으며 정답 문장으로 대체하지 않았다.
API 요청은 총 70회다. PDF·키보드는 시험 객체이고 실제 화면에 키를 보내지는 않았다.

| 단계 | 결과 | 시간 |
|---|---|---|
| 첫 대표 WAV 6개 | 6/6 | STT+판단 중앙값 1.17초 |
| 기존 핵심 WAV 전체 50개, 첫 구현 | 36/50 | STT+판단 중앙값 1.12초, API 0.36초 |
| 실패한 14개만 수정 후 재확인 | 12/14 | 캐시한 STT 시간+새 판단 중앙값 1.18초 |
| 첫/마지막·전체화면·확대·축소·내용 검색 제외, 새 텍스트 6개 | 6/6 | 판단 중앙값 0.37초, STT 미포함 |

첫 50개는 대표 6개와 나머지 44개를 합친 것으로 중복 호출하지 않았다.
초기 실패 14개에는 범위 밖 페이지/시간을 예외로 거절해 집계상 오류가 된 2개도 포함한다.
최종 코드는 이 두 요청을 `None`으로 반환한다.
실패를 확인한 뒤 숫자 표기와 동작 기준을 수정했다. 따라서 결과를 독립 평가 48/50이라고
표현하지 않는다. 정상 사례 전체를 다시 호출하는 대신 실패 사례와 추가 기능만 확인했다.

남은 사례:

- 16쪽 발화가 `여려섯 번째`로 받아써짐 → 숫자 후보가 없어 거절.
- 타이머 설정 금지가 `타임머 12 분 으로 설정 하마`로 받아써짐 → 설정 동작으로 오인.

후자는 STT에서 부정 표현이 손실된 사례다. 이를 막으려고 모든 요청에 확인이나 높은 신뢰도 기준을 붙이지 않았다.
추가 음성이나 사람 목소리의 성능은 아직 측정하지 않았다.
시간은 모델 로딩·버튼 녹음·실제 화면 갱신을 제외한 처리 시간이다.

기록: [요약](results/summary.json), [대표 6개](results/smoke.jsonl),
[나머지 44개](results/remaining.jsonl), [수정 후 14개](results/fix-check.jsonl),
[추가 텍스트](results/ui-text.jsonl), [실제 ITN 받아쓰기 캐시](results/stt-itn.json).

## 직접 실행

새 선택 모드는 `--natural jev-tools`다. 기존 기본 모드는 변경하지 않았다.
바탕화면 제어 프로그램의 목록에는 `Jev · 한국어 발표 도구`를 추가했다.

```bash
python voice_remote.py --natural jev-tools --pdf /path/to/slides.pdf
```

MuPDF에서 해당 PDF가 열려 있고 선택돼 있어야 한다. 기존 버튼·마이크·가상 키보드를 사용한다.
키는 기존 `~/.config/voice-remote/openrouter.key` 또는 `OPENROUTER_API_KEY`를 사용한다.

Pi에는 별도 실행 폴더를 준비했다. `~/Project/voice-remote`의 실행 파일은 교체하지 않았다.
모델은 기존 폴더를 심볼릭 링크로 재사용한다.

```bash
cd ~/.cache/text-jev-codex-20261128/voice-remote
~/Project/voice-remote/.venv/bin/python voice_remote.py --natural jev-tools --pdf /path/to/slides.pdf
```

Pi의 기존 데스크톱 터미널에서 실행한다. 버튼을 눌러 녹음하는 실제 하드웨어 동작은 아직 시험하지 않았다.
이 별도 실행본의 CLI 시작과 옵션 로딩은 확인했다.

## 시험 도구

```bash
python -m unittest discover -s experiments/text-jev -p test_text_decisions.py -v
python experiments/text-jev/run.py --cases experiments/audio-command/cases.json \
  --model-dir voice-remote/model --cache /tmp/text-jev-itn.json --output /tmp/text-jev-results.jsonl
```

`--ids`로 사례를 줄일 수 있다. 내용 찾기 4개는 자동 제외한다.
`--text '2분 맞추고 바로 시작해'`는 원음 없는 텍스트 확인이다.
캐시는 이번 실행의 ITN 결과 전용이며 다른 자료/모델과 섞어 쓰지 않는다.
검사는 후보 처리·작은 요청 구성·기존 실행기 연결 3개로 제한했다.

본편 기본 전환, 추가 모델 비교, 임계값 조합 실험은 이번 작업에 포함하지 않았다.
