"""Score a presentation command classifier on the shared labeled corpus."""

import argparse
from collections import Counter, defaultdict
import importlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from urllib.request import Request, urlopen


CASES_PATH = Path(__file__).with_name("cases.json")
ACTIONS = {"NEXT", "PREVIOUS", "GOTO", "NONE"}


def load_cases(path=CASES_PATH, locale="en"):
    with Path(path).open(encoding="utf-8-sig") as source:
        cases = json.load(source)
    return [case for case in cases if locale == "all" or case["locale"] == locale]


def make_http_classifier(endpoint, timeout=10, model="kev"):
    def classify(text, page_count):
        body = json.dumps({"text": text, "page_count": page_count, "model": model}).encode("utf-8")
        request = Request(
            endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    return classify


def evaluate(cases, classify):
    """Call classify(text, page_count) once per case. Return metrics and per-case results."""
    rows = []
    for case in cases:
        started = time.perf_counter()
        action, page, error = None, None, None
        try:
            result = classify(case["text"], case["page_count"])
            action, page = result.get("action"), result.get("page")
            if action not in ACTIONS:
                raise ValueError(f"invalid action {action!r}")
            if action == "GOTO":
                if type(page) is not int or not 1 <= page <= case["page_count"]:
                    raise ValueError(f"invalid page {page!r}")
            elif page is not None:
                raise ValueError(f"{action} carried a page")
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"

        wanted = case["expected_action"]
        if error is not None:
            outcome = "error"
        elif (action, page) == (wanted, case["expected_page"]):
            outcome = "exact"
        elif action == "NONE":
            outcome = "abstained"
        elif wanted == "NONE":
            outcome = "false_activation"
        elif action == wanted:
            outcome = "wrong_page"
        else:
            outcome = "wrong_action"

        rows.append({
            **case,
            "action": action,
            "page": page,
            "outcome": outcome,
            "intent_correct": error is None and action == wanted,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "error": error,
        })

    counts = Counter(row["outcome"] for row in rows)
    by_category = defaultdict(Counter)
    for row in rows:
        by_category[row["category"]][row["outcome"]] += 1
    latencies = sorted(row["latency_ms"] for row in rows)
    return {
        "summary": {
            "cases": len(rows),
            "intent_correct": sum(row["intent_correct"] for row in rows),
            "exact": counts["exact"],
            "abstained": counts["abstained"],
            "false_activation": counts["false_activation"],
            "wrong_page": counts["wrong_page"],
            "wrong_action": counts["wrong_action"],
            "errors": counts["error"],
            "p50_ms": statistics.median(latencies) if latencies else None,
            "p95_ms": latencies[math.ceil(len(latencies) * 0.95) - 1] if latencies else None,
        },
        "by_category": dict(by_category),
        "cases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--endpoint", help="HTTP POST URL")
    source.add_argument("--adapter", help="Python callable, in package.module:function form")
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--locale", choices=["en", "ko", "all"], default="en")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--model", choices=("kev", "gemma"), default="kev")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.endpoint:
        classifier = make_http_classifier(args.endpoint, args.timeout, args.model)
    else:
        module, separator, attr = args.adapter.partition(":")
        if not separator:
            parser.error("--adapter takes package.module:function")
        classifier = getattr(importlib.import_module(module), attr)
    report = evaluate(load_cases(args.cases, args.locale), classifier)
    if args.out:
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    sys.exit(1 if report["summary"]["errors"] else 0)
