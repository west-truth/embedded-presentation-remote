"""Actual Pi STT -> one Jev call -> existing executor with mock keyboard/PDF."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'voice-remote'))
from audio import SpeechRecognizer
from timer_controller import PresentationTimer
from text_decisions import JevClient, TextVoiceTools

LABELS = dict(NEXT='next_slide', PREVIOUS='previous_slide', FIRST='first_slide', LAST='last_slide', GOTO='go_to_page',
              TIMER_SET='set_timer', TIMER_SET_START='set_start_timer', TIMER_START='start_timer',
              TIMER_RESUME='start_timer', TIMER_PAUSE='pause_timer', TIMER_RESET='reset_timer',
              TIMER_STATUS='timer_status', FULLSCREEN='fullscreen', ZOOM_IN='zoom_in', ZOOM_OUT='zoom_out')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=HERE.parent / 'audio-command/cases.json')
    parser.add_argument('--ids', nargs='+')
    parser.add_argument('--model-dir', type=Path)
    parser.add_argument('--cache', type=Path, help='actual ITN STT transcripts; reused on subsequent runs')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--text', help='one typed-text probe; not an audio accuracy measurement')
    args = parser.parse_args()
    cases = ([{'id': 'typed-text', 'input_text': args.text}] if args.text is not None else
             json.loads(args.cases.read_text(encoding='utf-8-sig')))
    cases = [c for c in cases if c.get('category') != 'context' and (not args.ids or c['id'] in args.ids)]
    cache = json.loads(args.cache.read_text(encoding='utf-8')) if args.cache and args.cache.exists() else {}
    recognizer, load_ms = None, None
    client = JevClient()
    rows = []
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open('x', encoding='utf-8') as output:
            for case in cases:
                ctx = case.get('context', {})
                page = ctx.get('current_page', 15)
                presentation = SimpleNamespace(slides=dict.fromkeys(range(1, ctx.get('page_count', 30)+1)),
                                               observe=lambda: (page, []), visible_page=lambda: page)
                timer = PresentationTimer(clock=lambda: 0)
                timer.apply('set_start_timer', ctx.get('timer', {}).get('configured_seconds', 720))
                if ctx.get('timer', {}).get('state', 'PAUSED') != 'RUNNING':
                    timer.apply('pause_timer')
                service = TextVoiceTools(presentation, timer, client=client)
                row = {'id': case['id'], 'input_mode': 'text' if 'input_text' in case else 'stt',
                       'stt_cached': False, 'stt_ms': 0, 'error': None, 'result': None}
                keys = []
                keyboard = SimpleNamespace(send_command=lambda value: keys.append(value) or True)
                try:
                    if 'input_text' in case:
                        text = case['input_text']
                    elif case['id'] in cache:
                        saved = cache[case['id']]
                        text = saved['transcript']
                        row.update(stt_cached=True, stt_ms=saved['stt_ms'])
                    else:
                        if recognizer is None:
                            if args.model_dir is None:
                                parser.error('--model-dir is required for uncached WAVs')
                            started = time.perf_counter()
                            recognizer = SpeechRecognizer(args.model_dir, 4, language='ko', use_itn=True)
                            load_ms = round((time.perf_counter()-started)*1000, 3)
                        started = time.perf_counter()
                        text = recognizer.recognize(args.cases.parent / case['wav'])
                        row['stt_ms'] = round((time.perf_counter()-started)*1000, 3)
                        cache[case['id']] = {'transcript': text, 'stt_ms': row['stt_ms'], 'use_itn': True}
                        if args.cache:
                            args.cache.parent.mkdir(parents=True, exist_ok=True)
                            args.cache.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding='utf-8')
                    row['transcript'] = text
                    started = time.perf_counter()
                    command = service.decide_text(text)
                    row['decision_ms'] = round((time.perf_counter()-started)*1000, 3)
                    if command:
                        row['result'] = {'action': command.action, 'value': command.value}
                    with contextlib.redirect_stdout(io.StringIO()):
                        row['executed'] = service.execute(command, keyboard)
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    row['error'] = str(exc)
                row.update(candidates=service.trace.get('candidates', {}), calls=client.calls.copy(),
                           keyboard=keys, timer=timer.snapshot(), model_load_ms=load_ms)
                row['total_ms'] = round(row['stt_ms'] + row.get('decision_ms', 0), 3)
                if 'expected' in case:
                    label = case['expected']
                    expected = None if label['action'] == 'NONE' else {
                        'action': LABELS[label['action']], 'value': label.get('page', label.get('duration_seconds'))}
                    row.update(expected=expected, exact=row['error'] is None and row['result'] == expected)
                output.write(json.dumps(row, ensure_ascii=False)+'\n')
                output.flush()
                rows.append(row)
                print(json.dumps({k: row.get(k) for k in ('id', 'transcript', 'result', 'exact', 'error', 'total_ms')}, ensure_ascii=False), flush=True)
    finally:
        client.close()
    scored = [r for r in rows if 'exact' in r]
    print(json.dumps({'cases': len(rows), 'exact': sum(r['exact'] for r in scored),
                      'scored': len(scored), 'api_calls': sum(len(r['calls']) for r in rows),
                      'median_ms': statistics.median(r['total_ms'] for r in rows) if rows else None}), flush=True)


if __name__ == '__main__':
    main()
