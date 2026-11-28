"""Compare release-to-PDF times on the common blind audio clips."""

import json
import math
from pathlib import Path
import statistics
import tarfile


HERE = Path(__file__).resolve().parent
EARLIER = HERE.parent / "pi-speed-results.tar"
TAIL_MS = 200


def describe(values):
    data = sorted(values)
    if not data:
        return None
    return {
        "n": len(data),
        "min": round(data[0], 2),
        "p50": round(statistics.median(data), 2),
        "p95": round(data[math.ceil(len(data) * .95) - 1], 2),
        "max": round(data[-1], 2),
    }


def main():
    replay = json.loads((HERE / "pi-vosk-final-results.json").read_text(encoding="utf-8"))
    report = {
        "source": "Common 18 blind synthetic utterances on the Pi",
        "sensevoice_tail_method": "Add configured 200 ms tail to prior complete-PCM processing-to-screen observation",
        "vosk_tail_method": "Measure 40 ms paced PCM updates, including five actual quiet tail updates",
        "models": {},
    }
    with tarfile.open(EARLIER) as stream:
        for model, result in replay["models"].items():
            baseline_rows = json.load(stream.extractfile(f"four-threads-{model}.json"))
            baseline = {row["id"]: row for row in baseline_rows}
            pairs = [(baseline[row["id"]], row) for row in result["cases"]]
            both = [(old, live) for old, live in pairs if old["correct"] and live["correct"]
                    and live["action"] != "NONE" and live["release_to_visible_ms"] is not None]
            report["models"][model] = {
                "vosk": result["summary"],
                "sensevoice": {
                    "correct": sum(row["correct"] for row in baseline_rows),
                    "correct_moves": sum(row["correct"] and row["action"] != "NONE" for row in baseline_rows),
                    "false_activations": sum(old["action"] != "NONE" and live["expected_action"] == "NONE"
                                             for old, live in pairs),
                    "correct_move_pdf_ms_without_tail": describe(
                        row["ms"] for row in baseline_rows if row["correct"] and row["action"] != "NONE"
                    ),
                    "estimated_release_to_correct_pdf_ms": describe(
                        row["ms"] + TAIL_MS for row in baseline_rows if row["correct"] and row["action"] != "NONE"
                    ),
                },
                "matched_correct_moves": {
                    "ids": [old["id"] for old, _ in both],
                    "estimated_sensevoice_release_to_pdf_ms": describe(old["ms"] + TAIL_MS for old, _ in both),
                    "measured_vosk_release_to_pdf_ms": describe(live["release_to_visible_ms"] for _, live in both),
                    "estimated_reduction_ms": describe(
                        old["ms"] + TAIL_MS - live["release_to_visible_ms"] for old, live in both
                    ),
                },
            }
    output = HERE / "speed-comparison.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    for model, row in report["models"].items():
        print(model, json.dumps(row["matched_correct_moves"], ensure_ascii=False))


if __name__ == "__main__":
    main()
