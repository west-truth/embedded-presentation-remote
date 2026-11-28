"""Paired accuracy/latency analysis of a completed benchmark JSONL file."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import statistics


def percentile(values, q):
    return sorted(values)[math.ceil(len(values) * q) - 1] if values else None


def analyze(rows, cases):
    scored = [r for r in rows if not r["warmup"]]
    by_key = {(r["id"], r["repeat"], r["mode"]): r for r in scored}
    if len(by_key) != len(scored):
        raise ValueError("duplicate trials")
    repeats = sorted({r["repeat"] for r in scored})
    missing = [(c["id"], repeat, mode) for c in cases for repeat in repeats
               for mode in ("decisions", "flash") if (c["id"], repeat, mode) not in by_key]
    labels = {c["id"]: c for c in cases}
    pairs = []
    failures = []
    for case in cases:
        for repeat in repeats:
            d = by_key.get((case["id"], repeat, "decisions"))
            f = by_key.get((case["id"], repeat, "flash"))
            if d and f:
                if d["audio_sha256"] != f["audio_sha256"]:
                    raise ValueError("models did not receive the same WAV")
                pairs.append({"id": case["id"], "repeat": repeat,
                    "decisions_exact": d["exact"], "flash_exact": f["exact"],
                    "flash_minus_decisions_ms": round(f["latency_ms"] - d["latency_ms"], 2)
                        if not d["error"] and not f["error"] else None})
    for r in scored:
        if not r["exact"]:
            failures.append({"id": r["id"], "text": labels[r["id"]]["text"],
                "mode": r["mode"], "repeat": r["repeat"], "expected": r["expected"],
                "result": r["result"], "raw": r.get("raw"), "error": r["error"]})
    diffs = [p["flash_minus_decisions_ms"] for p in pairs if p["flash_minus_decisions_ms"] is not None]
    components = {}
    for mode in ("decisions", "flash"):
        mode_rows = [r for r in scored if r["mode"] == mode]
        pages = [r for r in mode_rows if r["expected"]["action"] == "GOTO"]
        timers = [r for r in mode_rows if "duration_seconds" in r["expected"]]
        def duration_matches(row):
            raw = row.get("raw") or {}
            m, s = raw.get("minutes"), raw.get("seconds")
            return type(m) is int and type(s) is int and m * 60 + s == row["expected"]["duration_seconds"]
        components[mode] = {
            "action_correct": sum((r.get("raw") or {}).get("action") == r["expected"]["action"] for r in mode_rows),
            "trials": len(mode_rows),
            "requested_page_number_correct": sum((r.get("raw") or {}).get("page") == r["expected"]["page"] for r in pages),
            "requested_page_number_trials": len(pages),
            "requested_duration_correct": sum(duration_matches(r) for r in timers),
            "requested_duration_trials": len(timers),
        }
    return {"complete_for_observed_repeats": not missing, "missing": missing,
        "pairs": len(pairs), "paired_valid_latency_samples": len(diffs),
        "components_ignoring_other_fields": components,
        "joint_accuracy_pairs": dict(Counter(
            "both_correct" if p["decisions_exact"] and p["flash_exact"] else
            "only_decisions_correct" if p["decisions_exact"] else
            "only_flash_correct" if p["flash_exact"] else "both_wrong" for p in pairs)),
        "flash_minus_decisions_ms": {"median": statistics.median(diffs) if diffs else None,
                                      "p95": percentile(diffs, .95)},
        "per_pair": pairs, "failures": failures}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("cases.json"))
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.result.read_text(encoding="utf-8").splitlines() if line.strip()]
    report = analyze(rows, json.loads(args.cases.read_text(encoding="utf-8-sig")))
    output = args.result.with_suffix(".analysis.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in ("per_pair", "failures")}, indent=2))
    print(f"Detailed analysis: {output}")
