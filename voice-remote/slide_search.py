"""Build a compact page catalog and retrieve candidates for large PDFs."""
from collections import Counter
import json
import math
import re
import unicodedata

from local_commands import slide_aliases
from presentation import Presentation, read_slides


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


class SearchablePresentation(Presentation):
    @staticmethod
    def read_slides(pdf):
        slides = read_slides(pdf, excerpt_chars=None)
        for page, aliases in slide_aliases(pdf, len(slides)).items():
            slides[page] = " | ".join(aliases) + "\n" + slides[page]
        return slides
