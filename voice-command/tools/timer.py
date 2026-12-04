"""발표 타이머 도구는 같은 타이머 상태를 공유한다."""
from . import ToolOutcome, ToolSpec


def apply_timer(context, request):
    state = context.timer.apply(request.tool_name, request.value, expected_revision=request.timer_revision)
    minutes, seconds = divmod(state["remaining_seconds"], 60)
    message = f"남은 시간 {minutes}분 {seconds:02d}초" if state["state"] != "IDLE" else "타이머 대기 중"
    return ToolOutcome(True, message, request.value, {"timer": state})


TOOLS = [
    ToolSpec(10, "set_timer", "지정한 시간으로 타이머 설정하고 대기", "code", "duration", False, apply_timer),
    ToolSpec(11, "set_start_timer", "지정한 시간으로 타이머 설정하고 바로 시작", "code", "duration", False, apply_timer),
    ToolSpec(12, "start_timer", "설정된 타이머 시작 또는 재개", "code", None, False, apply_timer),
    ToolSpec(13, "pause_timer", "타이머 잠깐 멈춤", "code", None, False, apply_timer),
    ToolSpec(14, "timer_status", "남은 발표 시간 조회", "code", None, False, apply_timer),
    ToolSpec(15, "reset_timer", "타이머 초기화 또는 종료", "code", None, False, apply_timer),
]
