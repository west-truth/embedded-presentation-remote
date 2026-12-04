"""MuPDF 전체화면과 확대·축소 키를 보낸다."""
from . import ToolOutcome, ToolSpec


def fullscreen(context, request):
    context.send_keys("FULLSCREEN", False)
    return ToolOutcome(True, "전체화면 키를 보냈습니다.")


def zoom_in(context, request):
    context.send_keys("ZOOM_IN", False)
    return ToolOutcome(True, "확대 키를 보냈습니다.")


def zoom_out(context, request):
    context.send_keys("ZOOM_OUT", False)
    return ToolOutcome(True, "축소 키를 보냈습니다.")


TOOLS = [
    ToolSpec(6, "fullscreen", "전체화면으로 전환하거나 전체화면 풀기", "code", None, True, fullscreen),
    ToolSpec(7, "zoom_in", "슬라이드 내용 확대, 더 크게", "code", None, True, zoom_in),
    ToolSpec(8, "zoom_out", "슬라이드 내용 축소, 더 작게", "code", None, True, zoom_out),
]
