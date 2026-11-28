"""Classify Korean slide commands with quantized MiniLM and cosine similarity."""

import argparse
import json
import platform
import time
import unicodedata
from collections import Counter
from pathlib import Path
from statistics import median

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer


MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
PAGE_LABELS = tuple(str(page) for page in range(1, 31))
LABELS = (*PAGE_LABELS, "NEXT", "PREVIOUS", "NONE")
INTENT_BY_LABEL = {label: "GOTO" if label in PAGE_LABELS else label for label in LABELS}
SINO = (
    "일 이 삼 사 오 육 칠 팔 구 십 십일 십이 십삼 십사 십오 십육 십칠 십팔 십구 "
    "이십 이십일 이십이 이십삼 이십사 이십오 이십육 이십칠 이십팔 이십구 삼십"
).split()
NATIVE = (
    "한 두 세 네 다섯 여섯 일곱 여덟 아홉 열 열한 열두 열세 열네 열다섯 열여섯 "
    "열일곱 열여덟 열아홉 스무 스물한 스물두 스물세 스물네 스물다섯 스물여섯 "
    "스물일곱 스물여덟 스물아홉 서른"
).split()
PAGE_TEMPLATES = (
    "{} 페이지", "{}페이지", "{}쪽", "{}번", "{}번 슬라이드", "{}장으로 가 줘",
    "{} 페이지 보여 줘", "{} 페이지로 이동해", "{}쪽을 열어 줘", "{} 페이지로 돌아가",
    "{}번 화면을 띄워 주세요", "슬라이드 {} 번으로 넘어가자",
)
DIRECTION_EXAMPLES = {
    "NEXT": (
        "다음", "다음 페이지", "다음 장 보여 줘", "슬라이드 한 장 넘겨 줘",
        "뒤로 한 장 넘기자", "다음 화면으로 이동해", "계속 다음으로 가자",
        "이어서 다음 슬라이드 띄워 줘", "한 페이지 넘겨 주세요", "한 장 더 넘겨",
    ),
    "PREVIOUS": (
        "이전", "이전 페이지", "앞 장 보여 줘", "이전 슬라이드로 돌아가",
        "한 장 전으로 이동해", "방금 보던 화면 다시 띄워 줘", "앞으로 한 장 돌아가",
        "직전 슬라이드를 열어 줘", "한 페이지 되돌려 주세요", "바로 전 장으로 가자",
    ),
    "NONE": (
        "안녕하세요", "고맙습니다", "발표를 시작하겠습니다", "여기서 잠깐 기다려 주세요",
        "현재 화면 그대로 두세요", "슬라이드를 넘기지 마세요", "이 페이지의 내용을 설명하겠습니다",
        "몇 페이지예요", "저는 이 부분이 중요하다고 생각합니다", "오른쪽 그림을 봐 주세요",
        "화면 밝기를 낮춰 줘", "삼십오 페이지 보여 줘", "사십 페이지로 이동해", "50쪽을 열어 줘",
        "A와 B라는 두 가지 방법이 있습니다", "다음에는 이 부분을 이야기하겠습니다",
        "앞 장에서 이 문제를 설명했습니다", "다음 장이랑 이전 장 중 어느 쪽이 좋을까요",
        "2번 문제를 풀겠습니다", "일 번과 이 번을 비교해 보세요", "두 페이지를 한꺼번에 넘겨 줘",
    ),
}


def normalize(text):
    normalized = unicodedata.normalize("NFKC", text).lower()
    text_without_punctuation = "".join(
        " " if unicodedata.category(char).startswith("P") else char
        for char in normalized
    )
    return " ".join(text_without_punctuation.split())


def reference_examples():
    examples = [(label, normalize(text)) for label, texts in DIRECTION_EXAMPLES.items() for text in texts]
    for label, sino, native in zip(PAGE_LABELS, SINO, NATIVE, strict=True):
        for word in (label, sino, native):
            examples.extend((label, normalize(template.format(word))) for template in PAGE_TEMPLATES)
        examples.extend(((label, label), (label, sino)))
    return list(dict.fromkeys(examples))


class Embedder:
    def __init__(self, model, tokenizer, threads):
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_names = [value.name for value in self.session.get_inputs()]

    def encode(self, texts):
        encodings = self.tokenizer.encode_batch(texts)
        arrays = {
            "input_ids": np.asarray([item.ids for item in encodings], dtype=np.int64),
            "attention_mask": np.asarray([item.attention_mask for item in encodings], dtype=np.int64),
            "token_type_ids": np.asarray([item.type_ids for item in encodings], dtype=np.int64),
        }
        tokens = self.session.run(None, {name: arrays[name] for name in self.input_names})[0]
        mask = arrays["attention_mask"][:, :, None].astype(np.float32)
        pooled = (tokens * mask).sum(axis=1) / mask.sum(axis=1)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)


class Classifier:
    def __init__(self, embedder, min_similarity, min_margin, anchor_batch_size):
        self.embedder = embedder
        self.min_similarity = min_similarity
        self.min_margin = min_margin
        self.examples = reference_examples()
        texts = [text for _, text in self.examples]
        self.anchors = np.concatenate([
            embedder.encode(texts[i:i + anchor_batch_size])
            for i in range(0, len(texts), anchor_batch_size)
        ])
        self.anchor_classes = np.asarray([LABELS.index(label) for label, _ in self.examples])
        self.anchor_texts = set(texts)

    def classify(self, text):
        normalized = normalize(text)
        if not normalized:
            return {
                "predicted": "NONE", "nearest": "NONE", "intent_predicted": "NONE",
                "intent_nearest": "NONE", "direction_predicted": "NONE", "direction_nearest": "NONE",
                "rejection": "blank", "best_examples": [],
            }

        query = self.embedder.encode([normalized])[0]
        similarities = np.einsum("ij,j->i", self.anchors, query)
        ranked_indices = similarities.argsort()[::-1]
        _, first_per_class = np.unique(self.anchor_classes[ranked_indices], return_index=True)
        best_indices = ranked_indices[np.sort(first_per_class)]
        best_examples = [
            {"label": self.examples[i][0], "example": self.examples[i][1], "similarity": round(float(similarities[i]), 6)}
            for i in best_indices[:3]
        ]
        ranked = [(self.examples[i][0], float(similarities[i])) for i in best_indices]
        intent_scores = {}
        for label, score in ranked:
            intent_scores.setdefault(INTENT_BY_LABEL[label], score)
        intent_ranked = list(intent_scores.items())
        direction_ranked = [(label, score) for label, score in intent_ranked if label != "GOTO"]

        nearest, predicted, rejection, margin = self.decision(ranked)
        intent_nearest, intent_predicted, _, intent_margin = self.decision(intent_ranked)
        direction_nearest, direction_predicted, _, _ = self.decision(direction_ranked)
        return {
            "predicted": predicted,
            "nearest": nearest,
            "rejection": rejection,
            "margin": round(margin, 6),
            "intent_predicted": intent_predicted,
            "intent_nearest": intent_nearest,
            "intent_margin": round(intent_margin, 6),
            "direction_predicted": direction_predicted,
            "direction_nearest": direction_nearest,
            "exact_anchor_match": normalized in self.anchor_texts,
            "best_examples": best_examples,
        }

    def decision(self, ranked):
        nearest, similarity = ranked[0]
        margin = similarity - ranked[1][1]
        rejection = None
        if nearest != "NONE":
            if similarity < self.min_similarity:
                rejection = "low_similarity"
            elif margin < self.min_margin:
                rejection = "low_margin"
        return nearest, "NONE" if rejection else nearest, rejection, margin


def elapsed_ms(start):
    return (time.perf_counter() - start) * 1000


def latency(values):
    if not values:
        return None
    return {"n": len(values), **dict(zip(("p50", "p95", "max"), np.percentile(values, (50, 95, 100)).round(3).tolist()))}


def error_type(predicted, expected):
    if predicted == expected:
        return "correct"
    if expected == "NONE":
        return "false_action"
    if predicted == "NONE":
        return "missed_action"
    if predicted in PAGE_LABELS and expected in PAGE_LABELS:
        return "wrong_page"
    if predicted in ("NEXT", "PREVIOUS") and expected in ("NEXT", "PREVIOUS"):
        return "wrong_direction"
    return "wrong_action_type"


def summary(rows, key, expected_key="expected"):
    stats = Counter(error_type(row[key], row[expected_key]) for row in rows)
    return {
        "count": len(rows),
        "correct": stats["correct"],
        "accuracy": stats["correct"] / len(rows) if rows else None,
        "by_outcome": dict(stats),
    }


def unique_rows(rows):
    result = {row["id"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("Input contains duplicate case IDs")
    return result


def evaluate(classifier, cases, transcripts, repeats):
    rows = []
    samples = []
    for case in cases:
        expected = str(case["expected"])
        if expected not in LABELS:
            raise ValueError(f"Unknown command label {expected!r} for case {case['id']!r}")
        transcript = transcripts[case["id"]]
        timings = []
        for _ in range(repeats):
            start = time.perf_counter()
            prediction = classifier.classify(transcript["text"])
            timings.append(elapsed_ms(start))
        samples.extend(timings)
        rows.append({
            "id": case["id"], "spoken": case["text"], "expected": expected,
            "intent_expected": INTENT_BY_LABEL[expected], "split": case.get("split"),
            "text": transcript["text"], "asr_ms": transcript.get("ms"),
            "embedding_ms": round(median(timings), 3),
            "embedding_samples_ms": [round(ms, 3) for ms in timings],
            **prediction,
        })
    return rows, samples


def read_rows(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--transcripts", type=Path, help="ASR JSON list of {id, text, ms}. Omit for spoken text.")
    parser.add_argument("--asr-platform", help="Platform that generated the supplied ASR timings.")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, help="Defaults to tokenizer.json next to the ONNX model.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--anchor-batch-size", type=int, default=1)
    parser.add_argument("--min-similarity", type=float, default=0.60)
    parser.add_argument("--min-margin", type=float, default=0.03)
    args = parser.parse_args()
    if min(args.threads, args.repeats, args.anchor_batch_size) < 1:
        parser.error("--threads, --repeats, and --anchor-batch-size must be positive")
    cases = read_rows(args.cases)
    case_ids = unique_rows(cases).keys()
    transcripts = unique_rows(read_rows(args.transcripts)) if args.transcripts else unique_rows(cases)
    if case_ids != transcripts.keys():
        parser.error(f"Case ID mismatch, missing={sorted(case_ids - transcripts.keys())}, extra={sorted(transcripts.keys() - case_ids)}")

    start = time.perf_counter()
    embedder = Embedder(args.model, args.tokenizer or args.model.with_name("tokenizer.json"), args.threads)
    model_load_ms = elapsed_ms(start)
    start = time.perf_counter()
    classifier = Classifier(embedder, args.min_similarity, args.min_margin, args.anchor_batch_size)
    anchor_prepare_ms = elapsed_ms(start)
    classifier.classify("테스트 페이지를 보여 줘")
    rows, samples = evaluate(classifier, cases, transcripts, args.repeats)
    total_latency = [row["asr_ms"] + row["embedding_ms"] for row in rows if isinstance(row["asr_ms"], (int, float))]
    pages = [row for row in rows if row["intent_expected"] == "GOTO"]
    directions = [row for row in rows if row["intent_expected"] != "GOTO"]
    report = {
        "model": MODEL_ID,
        "onnx_variant": args.model.name,
        "onnx_bytes": args.model.stat().st_size,
        "onnxruntime": ort.__version__,
        "platform": platform.platform(),
        "input": args.transcripts.name if args.transcripts else "spoken_text",
        "asr_platform": args.asr_platform,
        "threads": args.threads,
        "repeats": args.repeats,
        "min_similarity": args.min_similarity,
        "min_margin": args.min_margin,
        "anchors": len(classifier.examples),
        "anchor_batch_size": args.anchor_batch_size,
        "exact_anchor_matches": sum(row.get("exact_anchor_match", False) for row in rows),
        "model_load_ms": round(model_load_ms, 3),
        "anchor_prepare_ms": round(anchor_prepare_ms, 3),
        "embedding_ms": latency(samples),
        "asr_plus_embedding_ms": latency(total_latency) if args.asr_platform in (None, platform.system()) else None,
        "nearest": summary(rows, "nearest"),
        "guarded": summary(rows, "predicted"),
        "page_nearest": summary(pages, "nearest"),
        "page_guarded": summary(pages, "predicted"),
        "intent_nearest": summary(rows, "intent_nearest", "intent_expected"),
        "intent_guarded": summary(rows, "intent_predicted", "intent_expected"),
        "direction_nearest": summary(directions, "direction_nearest"),
        "direction_guarded": summary(directions, "direction_predicted"),
        "results": rows,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, indent=2))


if __name__ == "__main__":
    main()
