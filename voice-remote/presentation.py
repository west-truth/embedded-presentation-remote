"""Read slide text and track the selected MuPDF window on the Pi."""
import os
from pathlib import Path
import re
import subprocess
import threading
import time


def page_texts(pdf):
    text = subprocess.check_output(
        ["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"], encoding="utf-8")
    pages = text.split("\f")
    if pages[-1] == "":
        pages.pop()
    return pages


def read_slides(pdf, excerpt_chars=220):
    pages = page_texts(pdf)
    slides = {i: (page.strip() if excerpt_chars is None else " ".join(page.split())[:excerpt_chars])
              for i, page in enumerate(pages, 1)}
    notes = pdf.with_suffix(pdf.suffix + ".notes.txt")
    if notes.is_file():
        for line in notes.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"(\d+)\s+(.+)", line.strip())
            if match and int(match[1]) in slides:
                page = int(match[1])
                separator = "\n" if excerpt_chars is None else " "
                slides[page] = match[2][:180] + separator + slides[page]
    return slides


def xd(*args):
    return subprocess.check_output(["xdotool", *args], text=True, stderr=subprocess.DEVNULL,
                                   timeout=2).strip()


def open_presentation(pdf, presentation_type):
    window = os.environ.get("VOICE_PDF_WINDOW") or xd("getwindowfocus")
    if pdf is None or not os.environ.get("VOICE_PDF_WINDOW"):
        proc = Path("/proc") / xd("getwindowpid", window)
        argv = (proc / "cmdline").read_bytes().decode().split("\0")
        if Path(argv[0]).name != "mupdf-gl":
            raise ValueError("MuPDF에서 발표할 PDF를 열고 선택하세요.")
        files = [(proc / "cwd" / arg).resolve() for arg in argv if arg.lower().endswith(".pdf")]
        if len(files) != 1 or (pdf is not None and pdf.resolve() != files[0]):
            raise ValueError("선택한 PDF와 활성 MuPDF 창이 일치하지 않습니다.")
        pdf = files[0]
    os.environ["VOICE_PDF_WINDOW"] = window
    os.environ["VOICE_PDF_PATH"] = str(pdf.resolve())
    return presentation_type(pdf, window)


class Presentation:
    read_slides = staticmethod(read_slides)

    def __init__(self, pdf, window):
        self.pdf = pdf.resolve()
        self.window = window
        self.slides = self.read_slides(self.pdf)
        self.recent = []
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.watcher = threading.Thread(target=self.watch_pages, daemon=True)
        self.watcher.start()

    def visible_page(self):
        try:
            if xd("getwindowfocus") != self.window:
                return None
            title = xd("getwindowname", self.window)
        except (OSError, subprocess.SubprocessError):
            return None
        match = re.fullmatch(re.escape(self.pdf.name) + r" - (\d+)/(\d+)", title)
        if match and int(match[2]) == len(self.slides) and int(match[1]) in self.slides:
            return int(match[1])
        return None

    def observe(self):
        with self.lock:
            page = self.visible_page()
            if page and self.recent[-1:] != [page]:
                self.recent = (self.recent + [page])[-12:]
            return page, self.recent.copy()

    def watch_pages(self):
        while not self.stopped.is_set():
            try:
                self.observe()
            except (OSError, subprocess.SubprocessError):
                return
            self.stopped.wait(0.5)

    def close(self):
        self.stopped.set()
        self.watcher.join(timeout=3)
