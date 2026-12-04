"""발표 자료의 상대 이동과 쪽 번호 이동."""
from . import MAX_PAGE, ToolOutcome, ToolSpec


def next_slide(context, request):
    context.send_keys("NEXT", True)
    return ToolOutcome(True, "다음 장 키를 보냈습니다.")


def previous_slide(context, request):
    context.send_keys("PREVIOUS", True)
    return ToolOutcome(True, "이전 장 키를 보냈습니다.")


def first_slide(context, request):
    context.send_keys(1, True)
    return ToolOutcome(True, "첫 장으로 이동합니다.", 1)


def last_slide(context, request):
    if request.page_count > MAX_PAGE:
        return ToolOutcome(False, f"{MAX_PAGE}쪽을 넘는 번호는 입력할 수 없습니다.")
    context.send_keys(request.page_count, True)
    return ToolOutcome(True, "마지막 장으로 이동합니다.", request.page_count)


def go_to_page(context, request):
    context.send_keys(request.value, True)
    return ToolOutcome(True, f"{request.value}쪽으로 이동합니다.", request.value)


TOOLS = [
    ToolSpec(1, "next_slide", "다음 슬라이드 한 장, 앞으로 한 장", "code", None, True, next_slide),
    ToolSpec(2, "previous_slide", "이전 슬라이드 한 장, 뒤로 한 장", "code", None, True, previous_slide),
    ToolSpec(3, "first_slide", "첫 슬라이드, 맨 처음 장", "code", None, True, first_slide),
    ToolSpec(4, "last_slide", "마지막 슬라이드, 맨 끝 장", "code", None, True, last_slide),
    ToolSpec(5, "go_to_page", "번호로 지정한 슬라이드로 이동", "code", "page", True, go_to_page),
]
