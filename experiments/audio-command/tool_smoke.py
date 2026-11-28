"""Run mock-device Decisions smoke cases on original WAVs or their actual STT output."""

import argparse
import contextlib
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
EXPECTED_TOOLS = {
    "page-ko-wav-01": "next_slide", "page-ko-wav-05": "find_slide",
    "context-02": "find_slide", "timer-13": "configure_timer",
    "timer-09": "pause_timer", "page-ko-wav-08": "none",
}
ACTIONS = {"NEXT": "next_slide", "GOTO": "go_to_page",
           "TIMER_SET_START": "set_start_timer", "TIMER_PAUSE": "pause_timer"}


def default_gate_block(stages, threshold=0.8):
    for stage in stages:
        for field, selected in stage["choices"].items():
            if selected in ("none", "invalid", "unknown"):
                continue
            confidence = stage["confidence"].get(field)
            if (type(confidence) not in (int, float) or not math.isfinite(confidence)
                    or not threshold <= confidence <= 1):
                return {"stage": stage["stage"], "field": field, "choice": selected,
                        "confidence": confidence}
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice-root", type=Path, default=HERE.parent.parent / "voice-remote")
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--phase", choices=("router", "full", "both"), default="both")
    parser.add_argument("--skip-router", action="append", choices=EXPECTED_TOOLS, default=[])
    parser.add_argument("--ids", nargs="+", choices=EXPECTED_TOOLS, default=list(EXPECTED_TOOLS))
    parser.add_argument("--audio-only-router", action="store_true",
                        help="omit the context text block from first-stage requests")
    parser.add_argument("--input-mode", choices=("audio", "stt"), default="audio")
    parser.add_argument("--model-dir", type=Path, help="SenseVoiceSmall model directory for STT")
    parser.add_argument("--threads", type=int, default=4, help="CPU threads for STT")
    args = parser.parse_args()
    if args.input_mode == "stt" and (args.phase != "full" or args.audio_only_router or args.threads < 1):
        parser.error("STT requires --phase full, positive --threads, and the default router context")
    case_map = {case["id"]: case for case in json.loads(args.cases.read_text(encoding="utf-8-sig"))}
    selected = [case_map[case_id] for case_id in args.ids]
    sys.path.insert(0, str(args.voice_root.resolve()))
    from audio import SpeechRecognizer, read_recording
    from timer_controller import PresentationTimer
    from voice_tools import DecisionsClient, ROUTER_CONTEXT, ROUTER_RULES, TOOLS, VoiceTools, audio_input, choice

    source_sha256 = {name: hashlib.sha256((args.voice_root / name).read_bytes()).hexdigest()
                     for name in ("audio.py", "voice_tools.py", "timer_controller.py")}
    recognizer = None
    model_load_ms = None
    if args.input_mode == "stt":
        model_dir = args.model_dir or args.voice_root / "model"
        if not any(path.is_file() for path in (model_dir / "model.int8.onnx",
                                               model_dir / "sensevoice-ko" / "model.int8.onnx")):
            parser.error("SenseVoiceSmall weights not found in --model-dir")
        started = time.perf_counter()
        recognizer = SpeechRecognizer(model_dir, args.threads, language="ko")
        model_load_ms = round((time.perf_counter() - started) * 1000, 3)
    client = DecisionsClient(min_confidence=0)
    prior_start = None

    def run(phase, output):
        nonlocal prior_start
        for case in selected:
            case_id = case["id"]
            if phase == "router" and case_id in args.skip_router:
                continue
            wav = args.cases.parent / case["wav"]
            row = {"phase": phase, "id": case_id, "wav": case["wav"], "source_sha256": source_sha256,
                   "audio_sha256": hashlib.sha256(wav.read_bytes()).hexdigest()}
            row["variant"] = "audio_only" if ROUTER_CONTEXT is None or args.audio_only_router else "task_text_and_audio"
            row["input_mode"] = args.input_mode
            if recognizer is not None:
                row.update(variant="sensevoice_ko_stt_then_decisions", model_load_ms=model_load_ms,
                           stt_threads=args.threads, stt_ms=None, transcript=None, decision_ms=None)
            client.calls.clear()
            if phase == "router":
                prep_start = time.perf_counter()
                media = audio_input(wav)
                if not read_recording(wav)[1]:
                    raise ValueError(f"Silent source fixture: {case_id}")
                row["wav_prep_ms"] = round((time.perf_counter() - prep_start) * 1000, 3)
                expected = EXPECTED_TOOLS[case_id]
            else:
                ctx = case["context"]
                snapshot = ctx["timer"]
                now = 0
                timer = PresentationTimer(clock=lambda: now)
                timer.apply("set_start_timer", snapshot["configured_seconds"])
                now = snapshot["configured_seconds"] - snapshot["remaining_seconds"]
                if snapshot["state"] == "PAUSED":
                    timer.apply("pause_timer")
                presentation = SimpleNamespace(
                    pdf=Path("test-slides.pdf"), slides={int(k): v for k, v in ctx["slides"].items()},
                    observe=lambda: (ctx["current_page"], ctx["recent_pages"]),
                    visible_page=lambda: ctx["current_page"],
                )
                tools = VoiceTools(presentation, timer, client)
                keys = []
                keyboard = SimpleNamespace(send_command=lambda value: keys.append(value) or True)
                label = case["expected"]
                expected = None if label["action"] == "NONE" else {
                    "action": ACTIONS[label["action"]], "value": label.get("page", label.get("duration_seconds")),
                }
            if prior_start is not None:
                interval = 7.5 if phase == "router" else 15
                time.sleep(max(0, interval - (time.perf_counter() - prior_start)))
            prior_start = time.perf_counter()
            result = error = None
            executed = False
            try:
                if phase == "router":
                    context = None if args.audio_only_router else ROUTER_CONTEXT
                    result = client.ask("select_tool", media, context,
                                        {"tool": choice(ROUTER_RULES, TOOLS)})["tool"]
                else:
                    if recognizer is not None:
                        transcript = recognizer.recognize(wav)
                        decision_start = time.perf_counter()
                        row.update(transcript=transcript, stt_ms=round((decision_start - prior_start) * 1000, 3))
                        try:
                            command = tools.decide_text(transcript) if transcript else None
                        finally:
                            row["decision_ms"] = round((time.perf_counter() - decision_start) * 1000, 3) if transcript else 0
                    else:
                        router_override = (patch("voice_tools.ROUTER_CONTEXT", None)
                                           if args.audio_only_router else contextlib.nullcontext())
                        with router_override:
                            command = tools.decide(wav)
                    row["interpretation_ms"] = round((time.perf_counter() - prior_start) * 1000, 3)
                    if command is not None:
                        result = {"action": command.action, "value": command.value}
                    with contextlib.redirect_stdout(io.StringIO()):
                        executed = tools.execute(command, keyboard)
            except (OSError, ValueError) as exc:
                error = str(exc)
            elapsed = round((time.perf_counter() - prior_start) * 1000, 3)
            if phase == "router":
                row.update(api_ms=elapsed, tool=result, expected_tool=expected)
            else:
                row.update(total_ms=elapsed, result=result, expected=expected, executed=executed,
                           keyboard=keys, timer=timer.snapshot())
            exact = error is None and result == expected and (phase == "router" or executed == (expected is not None))
            row.update(stages=client.calls, default_gate_block=default_gate_block(client.calls), error=error, exact=exact)
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()

    try:
        with args.output.open("x", encoding="utf-8") as output:
            for phase in ("router", "full") if args.phase == "both" else (args.phase,):
                run(phase, output)
    finally:
        client.close()


if __name__ == "__main__":
    main()
