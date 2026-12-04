"""MuPDF의 X11 창과 PDF 검색 색인을 관리한다."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata


def read_slides(pdf):
    text = subprocess.check_output(
        ["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"],
        encoding="utf-8", stderr=subprocess.DEVNULL, timeout=15,
    )
    pages = text.split("\f")
    if pages[-1] == "":
        pages.pop()
    slides = {i: page.strip() for i, page in enumerate(pages, 1)}
    for suffix in (".notes.txt", ".commands.txt"):
        sidecar = pdf.with_suffix(pdf.suffix + suffix)
        try:
            lines = sidecar.read_text(encoding="utf-8-sig").splitlines()
        except (FileNotFoundError, UnicodeError, PermissionError):
            continue
        for line in lines:
            match = re.fullmatch(r"(\d+)\s+(.+)", line.strip())
            if match and int(match[1]) in slides:
                page = int(match[1])
                slides[page] = match[2][:180] + "\n" + slides[page]
    return slides


def xd(*args):
    return subprocess.check_output(["xdotool", *args], encoding="utf-8", errors="replace",
                                   stderr=subprocess.DEVNULL, timeout=2).strip()


class Presentation:
    def __init__(self):
        self.pdf = None
        self.window = None
        self.page_count = 0
        self.recent_pages = []
        self.slides = {}
        self.index = SlideIndex(self.slides)
        self.lock = threading.RLock()
        self.process = None

    def launch_or_attach(self, pdf_path):
        """같은 경로를 연 MuPDF 창을 재사용하거나 새 창 ID를 확보한다."""
        pdf = Path(pdf_path).expanduser().resolve()
        with self.lock:
            if not pdf.is_file() or sys.platform != "linux" or not os.environ.get("DISPLAY"):
                return False
            if not shutil.which("xdotool"):
                return False
            try:
                slides = read_slides(pdf)
                if not slides:
                    return False
                index = SlideIndex(slides)
            except (OSError, subprocess.SubprocessError, UnicodeError):
                return False

            attachment = self._find_window(pdf)
            if attachment is None:
                launched = self._launch_window(pdf)
                if launched is None:
                    return False
                attachment, self.process = launched

            self.window, self.page_count = attachment
            self.pdf, self.slides, self.index = pdf, slides, index
            self.recent_pages = []
            return True

    def _launch_window(self, pdf):
        try:
            process = subprocess.Popen(["mupdf-gl", str(pdf)], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return None
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and process.poll() is None:
            attachment = self._find_window(pdf)
            if attachment is not None:
                return attachment, process
            time.sleep(.05)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        return None

    @staticmethod
    def _window_pdf(window):
        pid = xd("getwindowpid", window)
        if not pid.isdecimal():
            return None
        proc = Path("/proc") / pid
        args = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0").split("\0")
        if not args or Path(args[0]).name != "mupdf-gl":
            return None
        cwd = (proc / "cwd").resolve()
        paths = [(cwd / arg).resolve() for arg in args[1:] if arg.lower().endswith(".pdf")]
        return paths[0] if len(paths) == 1 else None

    @staticmethod
    def _title_pages(title, pdf):
        name = pdf.name
        short_name = "..." + name.encode("utf-8")[-50:].decode("utf-8", errors="replace")
        match = re.fullmatch(r"(.*) - (\d+)/(\d+)", title)
        if match and match[1].removesuffix("*") in (name, short_name):
            page, count = int(match[2]), int(match[3])
            if 1 <= page <= count:
                return page, count
        return None

    def _find_window(self, pdf):
        try:
            windows = xd("search", "--name", r" - [0-9]+/[0-9]+$").splitlines()
        except (OSError, subprocess.SubprocessError):
            return None
        for window in windows:
            try:
                pages = self._title_pages(xd("getwindowname", window), pdf)
                if pages and self._window_pdf(window) == pdf:
                    return window, pages[1]
            except (OSError, subprocess.SubprocessError):
                continue
        return None

    def focus_window(self):
        with self.lock:
            if not self.window:
                return False
            try:
                if self._window_pdf(self.window) != self.pdf:
                    return False
                if xd("getwindowfocus") == self.window:
                    return True
                xd("windowactivate", "--sync", self.window)
                return xd("getwindowfocus") == self.window
            except (OSError, subprocess.SubprocessError):
                return False

    def visible_page(self, require_focus=True):
        """창 ID의 제목을 읽는다. 관찰만 할 때는 require_focus=False를 사용한다."""
        with self.lock:
            if not self.window or (require_focus and not self.focus_window()):
                return None
            try:
                pages = self._title_pages(xd("getwindowname", self.window), self.pdf)
            except (OSError, subprocess.SubprocessError):
                return None
            if pages and pages[1] == self.page_count:
                return pages[0]
            return None

    def wait_for_page_update(self, before, command):
        """가상 키 입력이 창 제목에 반영될 시간을 짧게 준다."""
        if (command == before or (command == "NEXT" and before == self.page_count)
                or (command == "PREVIOUS" and before == 1)):
            return
        deadline = time.monotonic() + .15
        while time.monotonic() < deadline and self.visible_page(require_focus=False) == before:
            time.sleep(.015)

    def snapshot(self):
        with self.lock:
            page = self.visible_page(require_focus=False)
            if page is not None and self.recent_pages[-1:] != [page]:
                self.recent_pages = (self.recent_pages + [page])[-12:]
            return {"pdf": str(self.pdf) if self.pdf else None, "window_id": self.window,
                    "current_page": page, "page_count": self.page_count,
                    "recent_pages": self.recent_pages.copy()}


WORD = re.compile(r"[a-z][a-z0-9]*|[가-힣]+")
MAX_CATALOG_PAGES = 60
MAX_CATALOG_CHARS = 6000
FILLER = re.compile(
    r"아까|방금|혹시|그|저|좀|다시|나온|나오는|있던|있는|관련된|내용|부분|"
    r"쪽(?:으로|을)?|장(?:으로|을)?|페이(?:지)?(?:로|를)?|슬라이드(?:로|를)?|"
    r"보여\w*|띄워\w*|찾아\w*|넘어\w*|가(?:요|자|줘|볼까요)?|줘|주세요|볼까요|해(?:줘|주세요)?"
)


def terms(text, *, query=False):
    words = WORD.findall(unicodedata.normalize("NFKC", text).casefold())
    if query:
        words = [word for word in words if not FILLER.fullmatch(word)]
    result = {word for word in words if len(word) >= 2}
    # Bigrams preserve partial matches such as '클리핑이' vs '클리핑'.
    for word in words:
        if "가" <= word[0] <= "힣":
            result.update(word[i:i + 2] for i in range(len(word) - 1))
    return result


class SlideIndex:
    def __init__(self, slides):
        self.pages = {}
        document_frequency = Counter()
        for page, text in slides.items():
            lines = tuple(dict.fromkeys(" ".join(line.split()) for line in (text or "").splitlines() if line.strip()))
            if lines:
                line_terms = [terms(line) for line in lines]
                page_terms = set().union(*line_terms)
                self.pages[page] = (lines, line_terms, page_terms)
                document_frequency.update(page_terms)
        count = len(self.pages)
        self.weight = {term: 1 + math.log((count + 1) / (frequency + 1))
                       for term, frequency in document_frequency.items()}
        self.catalog = {}
        if len(slides) <= MAX_CATALOG_PAGES:
            catalog = {page: " | ".join(lines[:3])[:140]
                       for page, (lines, _, _) in self.pages.items()}
            payload = {f"p{page}": excerpt for page, excerpt in catalog.items()}
            if len(json.dumps(payload, ensure_ascii=False)) <= MAX_CATALOG_CHARS:
                self.catalog = catalog

    def candidates(self, transcript, limit=5):
        query = terms(transcript, query=True)

        def score(matched):
            return sum(self.weight[term] for term in matched)

        ranked = []
        for page, (lines, line_terms, page_terms) in self.pages.items():
            overlap = query & page_terms
            if overlap:
                ranked.append((score(overlap) + score(query & line_terms[0]) * .35, page))

        snippets = {}
        for _, page in sorted(ranked, key=lambda item: (-item[0], item[1]))[:limit]:
            lines, line_terms, _ = self.pages[page]
            best_lines = sorted(range(1, len(lines)), key=lambda i: -score(query & line_terms[i]))[:3]
            snippets[page] = "\n".join(lines[i][:140] for i in (0, *sorted(best_lines)))[:420]
        return snippets
