"""Compare Korean Zipformer hotword scores on a shared set of 16 kHz WAVs."""

import argparse
import json
import platform
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import sentencepiece
import sherpa_onnx

APP_DIR = Path(__file__).resolve().parents[2] / "voice-remote"
if (APP_DIR / "audio.py").is_file():
    sys.path.insert(0, str(APP_DIR))

from audio import MODEL_FILES, SAMPLE_RATE, SpeechRecognizer


SCORES = (0.0, 1.2, 2.4)
SINO_ONES = " 일이삼사오육칠팔구"
NATIVE_ONES = ("", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")
NATIVE_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")
ACTION_HINTS = (
    "다음 쪽", "다음 장", "다음 페이지", "이전 쪽", "이전 장", "이전 페이지",
    "앞 페이지", "뒤 페이지", "앞으로", "뒤로", "넘겨", "되돌아가", "돌아가",
    "첫 페이지", "마지막 페이지", "맨 처음", "맨 끝",
)


def page_hints(max_page):
    # Fixed vocabulary based on the deck's page range, independent of the WAV manifest.
    yield from ACTION_HINTS
    for page in range(1, max_page + 1):
        tens, ones = divmod(page, 10)
        sino = (SINO_ONES[tens] if tens > 1 else "") + ("십" if tens else "")
        if ones:
            sino += SINO_ONES[ones]
        native = NATIVE_TENS[tens] + NATIVE_ONES[ones]
        if page == 20:
            native = "스무"
        for number in (str(page), sino, native):
            for suffix in ("쪽", "쪽으로", " 페이지", " 페이지로", " 장"):
                yield number + suffix


def prepare_hotwords(model_dir, temporary_dir, max_page):
    tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(model_dir / "bpe.model"))
    with (model_dir / MODEL_FILES["tokens"]).open(encoding="utf-8") as tokens_file:
        tokens = {line.rsplit(maxsplit=1)[0] for line in tokens_file if line.strip()}

    hints = {}
    for phrase in page_hints(max_page):
        ids = tokenizer.encode(phrase, out_type=int)
        pieces = tuple(tokenizer.id_to_piece(ids))
        if not ids or tokenizer.unk_id() in ids or not all(piece in tokens for piece in pieces):
            raise ValueError(f"Unsupported hotword {phrase!r}: {pieces!r}")
        hints.setdefault(pieces, phrase)

    vocabulary = model_dir / "bpe.vocab"
    if not vocabulary.is_file():
        vocabulary = temporary_dir / "bpe.vocab"
        with vocabulary.open("w", encoding="utf-8", newline="\n") as vocab_file:
            for i in range(tokenizer.get_piece_size()):
                vocab_file.write(f"{tokenizer.id_to_piece(i)}\t{tokenizer.get_score(i)}\n")

    hotwords_file = temporary_dir / "hotwords.txt"
    hotwords_file.write_text("\n".join(hints.values()) + "\n", encoding="utf-8", newline="\n")
    print(f"Validated {len(hints)} hotwords against SentencePiece and {len(tokens)} ASR tokens")
    for phrase in ("다음 페이지", "두쪽", "두 장", "십이쪽", "열두 장", "12쪽"):
        if phrase in hints.values():
            print(f"{phrase}: {' '.join(tokenizer.encode(phrase, out_type=str))}")
    return vocabulary, hotwords_file


class BiasRecognizer(SpeechRecognizer):
    def __init__(self, model_dir, threads, vocabulary, hotwords_file, score):
        self.offline = False
        model_files = {kind: str(model_dir / name) for kind, name in MODEL_FILES.items()}
        self.model = sherpa_onnx.OnlineRecognizer.from_transducer(
            **model_files,
            num_threads=threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=80,
            provider="cpu",
            decoding_method="modified_beam_search",
            max_active_paths=4,
            modeling_unit="bpe",
            bpe_vocab=str(vocabulary),
            hotwords_file=str(hotwords_file) if score else "",
            hotwords_score=score,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--max-page", type=int, choices=range(1, 100), metavar="1-99", default=30)
    parser.add_argument("--variant", type=int, choices=range(len(SCORES)), action="append",
                        help="Run only the given variant index. Repeat to select multiple variants.")
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
    if not cases:
        parser.error("--cases must contain at least one recording")
    output_dir = args.output_dir or args.cases.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Host={socket.gethostname()} Platform={platform.platform()} sherpa-onnx={sherpa_onnx.__version__}")
    print(f"Model={args.model_dir}, CPU threads={args.threads}, modified_beam_search paths=4")
    with TemporaryDirectory(prefix="zipformer-bias-") as temporary_dir:
        vocabulary, hotwords_file = prepare_hotwords(args.model_dir, Path(temporary_dir), args.max_page)
        for index in args.variant or range(len(SCORES)):
            score = SCORES[index]
            recognizer = BiasRecognizer(args.model_dir, args.threads, vocabulary, hotwords_file, score)
            recognizer.recognize(args.cases.parent / cases[0]["wav"])
            rows = []
            for case in cases:
                wav = args.cases.parent / case["wav"]
                start = perf_counter()
                transcript = recognizer.recognize(wav)
                elapsed_ms = (perf_counter() - start) * 1000
                rows.append({"id": case["id"], "text": transcript, "ms": round(elapsed_ms, 2)})
            del recognizer

            output = output_dir / f"asr-bias{index}.json"
            output.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Score={score}: {len(rows)} transcriptions in {output.name}", flush=True)


if __name__ == "__main__":
    main()
