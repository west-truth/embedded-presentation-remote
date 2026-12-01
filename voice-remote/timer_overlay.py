"""Show brief timer notifications without taking focus from the presentation."""
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import subprocess
import sys
import threading


DISPLAY_MS = 4000
TIMER_ACTION_LABELS = {
    "set_timer": "발표 시간 설정",
    "set_start_timer": "시간 설정 후 시작",
    "start_timer": "타이머 시작 / 재개",
    "resume_timer": "타이머 재개",
    "pause_timer": "타이머 일시정지",
    "reset_timer": "타이머 초기화",
    "timer_status": "남은 시간 조회",
}
TIMER_EVENT_LABELS = {
    "MILESTONE_180": "3분 남음",
    "MILESTONE_120": "2분 남음",
    "MILESTONE_60": "1분 남음",
    "FINISHED": "발표 시간 종료",
    "IDLE_RESET": "미사용 시간 초과 · 자동 초기화",
}


class TimerOverlay:
    def __init__(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk

        self.glib = GLib
        self.window = Gtk.Window(type=Gtk.WindowType.POPUP, title="발표 타이머 알림")
        self.window.set_accept_focus(False)
        self.window.set_focus_on_map(False)
        self.window.set_keep_above(True)
        style = Gtk.CssProvider()
        style.load_from_data(b"window { background: #14181f; border: 2px solid #3b82f6; }")
        self.window.get_style_context().add_provider(style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.label = Gtk.Label(xalign=0, margin=14)
        self.window.add(self.label)
        self.label.show()
        self.hide_source = None

    def show(self, notice, state):
        title = TIMER_ACTION_LABELS.get(notice) or TIMER_EVENT_LABELS.get(notice)
        if title is None:
            return
        minutes, seconds = divmod(state["remaining_seconds"], 60)
        remaining = f"남은 시간 {minutes:02}:{seconds:02}" if state["state"] != "IDLE" else "미설정"
        self.label.set_markup(f'<span foreground="#9bc2ff">{self.glib.markup_escape_text(title)}</span>\n'
                              f'<span foreground="#ffffff" weight="bold" size="large">{remaining}</span>')
        display = self.window.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        geometry = monitor.get_geometry()
        size = self.window.get_preferred_size()[1]
        self.window.resize(size.width, size.height)
        self.window.move(geometry.x + max(0, geometry.width - size.width - 20), geometry.y + 20)
        self.window.show()
        self.window.get_window().raise_()
        if self.hide_source is not None:
            self.glib.source_remove(self.hide_source)
        self.hide_source = self.glib.timeout_add(DISPLAY_MS, self.hide)

    def hide(self):
        self.hide_source = None
        self.window.hide()
        return False

    def close(self):
        if self.hide_source is not None:
            self.glib.source_remove(self.hide_source)
        self.window.destroy()


@contextmanager
def standalone_overlay():
    """Let direct CLI runs show notices through the desktop's system Python."""
    if not os.environ.get("DISPLAY"):
        yield None
        return
    try:
        process = subprocess.Popen(
            ["/usr/bin/python3", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, text=True, encoding="utf-8",
            env={**os.environ, "GDK_BACKEND": "x11"}, start_new_session=True,
        )
    except OSError:
        yield None
        return
    lock = threading.Lock()

    def show(notice, state):
        with lock, suppress(OSError):
            process.stdin.write(json.dumps([notice, state]) + "\n")
            process.stdin.flush()

    try:
        yield show
    finally:
        with lock, suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait()


def run_overlay():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    if not Gtk.init_check()[0]:
        return
    overlay = TimerOverlay()

    def receive_notices():
        for line in sys.stdin:
            GLib.idle_add(overlay.show, *json.loads(line))
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=receive_notices, daemon=True).start()
    try:
        Gtk.main()
    finally:
        overlay.close()


if __name__ == "__main__":
    run_overlay()
