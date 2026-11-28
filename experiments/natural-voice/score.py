"""Compare saved model predictions using the same PDF page policy as the PC."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "voice-remote"))
from decision_pages import decide


def load(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, list):
        return data
    if "cases" in data:
        return data["cases"]
    return [case for language in data.values() for case in language["cases"]]


def score(rows, threshold):
    counts = Counter()
    for row in rows:
        action = row["action"]
        probability = row.get("probabilities", {}).get(action, row.get("confidence", 1))
        result = decide(row["text"], row["page_count"], action, probability, threshold)
        expected = (row["expected_action"], row["expected_page"])
        if (result["action"], result["page"]) == expected:
            counts["exact"] += 1
        elif result["action"] == "NONE":
            counts["miss"] += 1
        else:
            counts["wrong_move"] += 1
    return {
        "count": len(rows), "exact": counts["exact"], "miss": counts["miss"],
        "wrong_move": counts["wrong_move"],
        "median_ms": round(statistics.median(r["latency_ms"] for r in rows), 1),
    }


def calibration_cost(rows, threshold):
    result = score(rows, threshold)
    # A wrong page during a talk costs more than asking the speaker to repeat.
    return 4 * result["wrong_move"] + result["miss"], result["wrong_move"], threshold


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dev", "text", "stt"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--fixed", type=float, help="Use an already frozen threshold")
    args = parser.parse_args()
    dev = load(args.dev)
    threshold = args.fixed
    if threshold is None:
        grid = [0, .30, .40, .50, .60, .70, .80, .85, .90, .95, .99]
        threshold = min(grid, key=lambda value: calibration_cost(dev, value))
    report = {"minimum": threshold, "calibration": score(dev, threshold)}
    for name in ("text", "stt"):
        rows = load(getattr(args, name))
        for lang in sorted({r["locale"] for r in rows}):
            report[f"{name}_{lang}"] = score([r for r in rows if r["locale"] == lang], threshold)
    print(json.dumps(report, indent=2))
