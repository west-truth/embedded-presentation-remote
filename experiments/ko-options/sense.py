"""Run the same Korean SenseVoice weights with and without inverse text normalization."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time

import sherpa_onnx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "voice-remote"))
from audio import SpeechRecognizer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--variant", choices=["sense", "itn"])
    args = parser.parse_args()
    cases = json.loads((args.work / "cases.json").read_text(encoding="utf-8-sig"))
    for itn, name in [(False, "sense"), (True, "itn")]:
        if args.variant and name != args.variant:
            continue
        recognizer = SpeechRecognizer.__new__(SpeechRecognizer)
        recognizer.offline = True
        recognizer.model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(args.model / "model.int8.onnx"), tokens=str(args.model / "tokens.txt"),
            language="ko", use_itn=itn, num_threads=4, provider="cpu")
        recognizer.recognize(args.work / cases[0]["wav"])
        rows = []
        for case in cases:
            start = time.perf_counter()
            text = recognizer.recognize(args.work / case["wav"])
            rows.append({"id":case["id"], "text":text, "ms":round(1000*(time.perf_counter()-start),1)})
        (args.work / f"asr-{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(name, len(rows), statistics.median(r["ms"] for r in rows), flush=True)
        del recognizer


if __name__ == "__main__":
    main()
