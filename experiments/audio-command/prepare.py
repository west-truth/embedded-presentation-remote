"""Build a reproducible synthetic Korean audio corpus; no recorded human voices."""
import copy
import json
import os
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
CONTEXT = {
    "page_count": 30, "current_page": 15, "recent_pages": [3, 8, 12, 15],
    "slides": {str(i): f"{i}쪽" for i in range(1, 31)},
    "timer": {"state": "PAUSED", "configured_seconds": 720, "remaining_seconds": 305},
}
CONTEXT["slides"].update({"3": "프로젝트 목표", "8": "GPIO 버튼과 LED 배선도",
                          "12": "USB 마이크 드라이버", "15": "음성 명령 처리 흐름",
                          "22": "음성 명령 인식 실험 결과", "30": "결론"})
NEW = [
    ("timer-01", "열두 분 타이머 맞춰 줘", {"action": "TIMER_SET", "duration_seconds": 720}),
    ("timer-02", "십이 분 삼십 초로 설정해 줘", {"action": "TIMER_SET", "duration_seconds": 750}),
    ("timer-03", "삼십 초 타이머 맞춰 줘", {"action": "TIMER_SET", "duration_seconds": 30}),
    ("timer-04", "일 분 오 초로 맞춰 줘", {"action": "TIMER_SET", "duration_seconds": 65}),
    ("timer-05", "스물한 분으로 타이머 설정해 줘", {"action": "TIMER_SET", "duration_seconds": 1260}),
    ("timer-06", "한 시간 반 타이머 맞춰 줘", {"action": "TIMER_SET", "duration_seconds": 5400}),
    ("timer-07", "십이 분, 아니 십오 분으로 맞춰 줘", {"action": "TIMER_SET", "duration_seconds": 900}),
    ("timer-08", "발표 타이머 시작해", {"action": "TIMER_START"}),
    ("timer-09", "타이머 잠깐 멈춰 줘", {"action": "TIMER_PAUSE"}),
    ("timer-10", "멈춘 타이머 다시 이어서 시작해", {"action": "TIMER_RESUME"}),
    ("timer-11", "시간 얼마나 남았어", {"action": "TIMER_STATUS"}),
    ("timer-12", "타이머 초기화해 줘", {"action": "TIMER_RESET"}),
    ("timer-13", "이 분으로 맞추고 바로 시작해", {"action": "TIMER_SET_START", "duration_seconds": 120}),
    ("timer-14", "타이머 십이 분으로 설정하지 마", {"action": "NONE"}),
    ("timer-15", "발표 시간은 십이 분 정도 걸립니다", {"action": "NONE"}),
    ("timer-16", "십이 분이나 십오 분 중에 뭐가 좋을까", {"action": "NONE"}),
    ("timer-17", "백이십일 분 타이머 설정해", {"action": "NONE"}),
    ("timer-18", "마이너스 이 분 타이머 맞춰 줘", {"action": "NONE"}),
    ("context-01", "아까 배선도 다시 보여 줘", {"action": "GOTO", "page": 8}),
    ("context-02", "인식 실험 결과 있는 쪽 보여 줘", {"action": "GOTO", "page": 22}),
    ("context-03", "방금 보던 페이지로 돌아가 줘", {"action": "GOTO", "page": 12}),
    ("context-04", "예산 내역 페이지 보여 줘", {"action": "NONE"}),
]


def main():
    source = Path(os.environ["LOCALAPPDATA"]) / "team8-voice/evaluation/ko-options"
    rows = json.loads((source / "cases.json").read_text(encoding="utf-8-sig"))
    (HERE / "wav").mkdir(parents=True, exist_ok=True)
    cases = []
    for row in rows:
        name = "page-" + row["id"]
        destination = HERE / "wav" / (name + ".wav")
        shutil.copyfile(source / row["wav"], destination)
        answer = row["expected"]
        expected = {"action": "GOTO", "page": int(answer)} if answer.isdecimal() else {"action": answer}
        cases.append({"id": name, "category": "page", "text": row["text"],
            "wav": "wav/" + destination.name, "source": "Microsoft Heami Desktop synthetic (existing corpus)",
            "expected": expected, "context": copy.deepcopy(CONTEXT)})
    for name, text, expected in NEW:
        context = copy.deepcopy(CONTEXT)
        if expected["action"] in ("TIMER_PAUSE", "TIMER_STATUS", "TIMER_RESET"):
            context["timer"]["state"] = "RUNNING"
        cases.append({"id": name, "category": name.split("-")[0], "text": text,
            "wav": f"wav/{name}.wav", "source": "Microsoft Heami Desktop synthetic (new fixture)",
            "expected": expected, "context": context})
    (HERE / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared {len(cases)} case labels; run synthesize.ps1 for {len(NEW)} new WAV files.")


if __name__ == "__main__":
    main()
