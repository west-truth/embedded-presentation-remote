"""Compare final Jev actions on saved transcripts. Reuse responses for identical requests."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "voice-remote"))
from decision_client import ask_jev, jev_command


def korean_labels(n):
    digits = " 일이삼사오육칠팔구"
    tens, ones = divmod(n, 10)
    sino = (digits[tens] if tens > 1 else "") + ("십" if tens else "") + (digits[ones] if ones else "")
    prefix = ["", "열", "스물", "서른"][tens]
    native = prefix + ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"][ones]
    aliases = [sino + " 쪽", native + " 번째"]
    if tens and ones:
        aliases += [prefix + str(ones) + "번째"]
    return ", ".join(aliases)


def korean_choices(text, choices, language):
    choices = {k:(v + " " + korean_labels(int(k)) if k.isdigit() else v) for k,v in choices.items()}
    return ask_jev(text, choices, language)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--labels", action="store_true")
    args = parser.parse_args()
    cases = json.loads((args.work/"cases.json").read_text(encoding="utf-8-sig"))
    cache_path = args.work / ("jev-labels-cache.json" if args.labels else "jev-cache.json")
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    data = {f.stem:json.loads(f.read_text(encoding="utf-8-sig")) for f in args.inputs}
    texts = sorted({r["text"] for rows in data.values() for r in rows} - set(cache))
    key = (ROOT / "openrouter api.txt").read_text(encoding="utf-8-sig").strip()
    def infer(text):
        result = jev_command(text, 30, "ko") if text.strip() else None
        return str(result) if result is not None else "NONE"
    with patch("decision_client.Path.read_text", return_value=key), \
         patch("decision_client.ask_jev", korean_choices if args.labels else ask_jev), ThreadPoolExecutor(3) as pool:
        for text, action in zip(texts, pool.map(infer,texts)):
            cache[text] = action
            cache_path.write_text(json.dumps(cache,ensure_ascii=False),encoding="utf-8")
    for name,rows in data.items():
        answers = {r["id"]:cache[r["text"]] for r in rows}
        assert len(answers)==len(cases)
        results = [dict(id=c["id"],expected=c["expected"],action=answers[c["id"]]) for c in cases]
        tag = "-labels" if args.labels else ""
        (args.work / f"result-{name}{tag}.json").write_text(json.dumps(results,indent=2),encoding="utf-8")
        print(name+tag, sum(r["expected"]==r["action"] for r in results), "/",len(results))


if __name__=="__main__":
    main()
