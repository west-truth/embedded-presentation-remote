"""각 플러그인의 TOOLS 목록에서 화면과 Decision에 필요한 도구를 수집한다."""
from dataclasses import dataclass, field
from importlib import import_module
from pkgutil import iter_modules
from typing import Callable

from modules.presentation import Presentation
from modules.timer_core import PresentationTimer

MAX_PAGE = 9999


@dataclass(frozen=True)
class ToolRequest:
    tool_name: str
    value: int | None = None
    text: str = ""
    page_before: int | None = None
    page_count: int = 0
    timer_revision: int | None = None


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    message: str
    value: int | None = None
    details: dict = field(default_factory=dict)


@dataclass
class ToolContext:
    presentation: Presentation
    timer: PresentationTimer
    send_keys: Callable[[int | str, bool], None]
    choose_slide: Callable[[str, dict[int, str]], tuple[int | None, dict]]


@dataclass(frozen=True)
class ToolSpec:
    id: int
    name: str
    description: str
    kind: str
    param_field: str | None
    needs_pdf: bool
    handler: Callable[[ToolContext, ToolRequest], ToolOutcome]


def valid_value(field, value, page_count):
    if field is None:
        return True
    maximum = min(page_count, MAX_PAGE) if field == "page" else 7200
    return type(value) is int and 1 <= value <= maximum


class ToolRegistry:
    def __init__(self, specs=None):
        if specs is None:
            specs = []
            for plugin in iter_modules(__path__):
                module = import_module(f".{plugin.name}", __name__)
                specs.extend(getattr(module, "TOOLS", ()))
        self.specs = tuple(sorted(specs, key=lambda spec: spec.id))
        self.by_id = {}
        self.by_name = {}
        for spec in self.specs:
            if (spec.id <= 0 or spec.id in self.by_id or spec.name == "none"
                    or spec.name in self.by_name):
                raise ValueError(f"도구 번호 또는 이름이 유효하지 않습니다: {spec.id}, {spec.name}")
            if spec.kind not in ("code", "system2") or spec.param_field not in (None, "page", "duration"):
                raise ValueError(f"도구 종류 또는 매개변수가 유효하지 않습니다: {spec.name}")
            self.by_id[spec.id] = spec
            self.by_name[spec.name] = spec

    def get(self, name_or_id):
        if type(name_or_id) is int:
            return self.by_id.get(name_or_id)
        if isinstance(name_or_id, str):
            return self.by_name.get(name_or_id)
        return None

    def list_specs(self):
        return [{"id": spec.id, "name": spec.name, "kind": spec.kind, "description": spec.description,
                 "param_field": spec.param_field, "needs_pdf": spec.needs_pdf} for spec in self.specs]

    def execute(self, context, request):
        spec = self.get(request.tool_name)
        if spec is None:
            return ToolOutcome(False, "등록된 도구가 없습니다.")
        if spec.needs_pdf and request.page_before is None:
            return ToolOutcome(False, "발표 PDF 창을 찾을 수 없습니다.")
        if not valid_value(spec.param_field, request.value, request.page_count):
            message = ("자료 범위 안의 쪽 번호를 지정하세요." if spec.param_field == "page"
                       else "타이머는 1초~120분으로 설정하세요.")
            return ToolOutcome(False, message)
        return spec.handler(context, request)
