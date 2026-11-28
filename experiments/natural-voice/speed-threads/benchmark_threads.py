"""Benchmark the current Pi English SenseVoice recognizer on fixed WAVs."""

from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter
import wave


PROJECT = Path.home() / "Project/voice-remote"
CACHE = Path.home() / ".cache/team8-natural-evaluation"
DEST = Path(__file__).resolve().parent
SHORT = [2, 5, 11, 19]
LONG = [3, 6, 14, 20]
CLIPS = [number for pair in zip(SHORT, LONG) for number in pair]
ORDERS = [[2, 3, 4], [4, 3, 2]]

sys.path.insert(0, str(PROJECT))
from audio import SpeechRecognizer


def clip_path(number):
    return CACHE / "wav" / f"wav-{number:02d}.wav"


def read_device(action):
    try:
        return subprocess.check_output(["vcgencmd", action], text=True, stderr=subprocess.STDOUT,
                                       timeout=4).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unavailable ({exc})"


def hardware():
    return {"temp": read_device("measure_temp"), "throttled": read_device("get_throttled")}


def clip_meta(number):
    path = clip_path(number)
    with wave.open(str(path), "rb") as wav:
        assert (wav.getframerate(), wav.getsampwidth(), wav.getnchannels()) == (16000, 2, 1)
        seconds = wav.getnframes() / wav.getframerate()
    return {"clip": path.name, "duration_s": round(seconds, 3),
            "group": "short" if number in SHORT else "long",
            "sha256": sha256(path.read_bytes()).hexdigest()}


def timed(recognizer, path):
    began = perf_counter()
    result = recognizer.recognize(path)
    return result, round((perf_counter() - began) * 1000, 2)


def stats(rows):
    latency = sorted(row["ms"] for row in rows)
    return {
        "count": len(latency),
        "mean_ms": round(statistics.mean(latency), 2),
        "median_ms": round(statistics.median(latency), 2),
        "p95_ms": latency[math.ceil(len(latency) * .95) - 1],
        "min_ms": latency[0],
        "max_ms": latency[-1],
    }


def main():
    started = perf_counter()
    weights = PROJECT / "model/sensevoice-ko/model.int8.onnx"
    assert weights.is_file(), weights
    clips = {number: clip_meta(number) for number in CLIPS}
    report = {
        "model": str(weights),
        "decode_options": {"language": "en", "provider": "cpu", "use_itn": False},
        "warmup_clip": clip_path(8).name,
        "configuration_order": ORDERS,
        "clips": list(clips.values()),
        "initial_hardware": hardware(),
        "runs": [],
    }
    print("Initial", report["initial_hardware"], flush=True)
    for repetition, order in enumerate(ORDERS, 1):
        for position, threads in enumerate(order):
            before = hardware()
            began = perf_counter()
            recognizer = SpeechRecognizer(PROJECT / "model", threads, 30, language="en")
            load_ms = round((perf_counter() - began) * 1000, 2)
            assert recognizer.offline
            _, warmup_ms = timed(recognizer, clip_path(8))
            group_order = CLIPS if repetition == 1 else CLIPS[::-1]
            advance = position * 2
            clip_order = group_order[advance:] + group_order[:advance]
            measured = []
            for clip in clip_order:
                transcript, ms = timed(recognizer, clip_path(clip))
                assert transcript.strip(), clips[clip]["clip"]
                measured.append({**clips[clip], "ms": ms, "transcript": transcript})
            del recognizer
            after = hardware()
            run = {
                "repeat": repetition, "threads": threads, "model_load_ms": load_ms,
                "warmup_ms_excluded": warmup_ms, "hardware_before": before,
                "hardware_after": after, "summary": stats(measured), "rows": measured
            }
            report["runs"].append(run)
            print(f"round {repetition}, {threads} threads: {run['summary']['median_ms']} ms; {after}", flush=True)

    combined = defaultdict(list)
    for run in report["runs"]:
        combined[run["threads"]].extend(run["rows"])
    baselines = {(r["repeat"], row["clip"]): row for r in report["runs"] if r["threads"] == 2 for row in r["rows"]}
    mismatches = []
    comparisons = {}
    for threads, rows in sorted(combined.items()):
        entries = [(run["repeat"], row) for run in report["runs"] if run["threads"] == threads for row in run["rows"]]
        for repeat, row in entries:
            baseline = baselines[(repeat, row["clip"])]
            if row["transcript"] != baseline["transcript"]:
                mismatches.append({"repeat": repeat, "threads": threads, "clip": row["clip"],
                                   "baseline": baseline["transcript"], "observed": row["transcript"]})
        speedup = statistics.median(baselines[(repeat, row["clip"])]["ms"] / row["ms"] for repeat,row in entries)
        comparisons[str(threads)] = {
            "all": stats(rows),
            "short": stats([row for row in rows if row["group"] == "short"]),
            "long": stats([row for row in rows if row["group"] == "long"]),
            "paired_speedup_median": round(speedup, 3),
        }
    report["summaries"] = comparisons
    report["mismatches_vs_2_threads"] = mismatches
    report["baseline_repeated_transcript_identical"] = all(
        baselines[(1, clip["clip"])]["transcript"] == baselines[(2, clip["clip"])]["transcript"]
        for clip in clips.values()
    )
    report["final_hardware"] = hardware()
    report["elapsed_s"] = round(perf_counter() - started, 2)
    path = DEST / "thread-results.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"summaries": comparisons, "mismatch_count": len(mismatches),
                      "hardware": report["final_hardware"], "elapsed_s": report["elapsed_s"]}), flush=True)


if __name__ == "__main__":
    main()
