"""Eval cases for the router (#255) from the logged chat (traces.*), local Postgres only.

    U=$(scripts/pg_local.sh url) .venv/bin/python ml/router/build_cases.py

Writes ml/router/cases.jsonl (gitignored: real messages). One line per user turn:
  text       what the user typed (the tracker's context line stripped)
  doc_id     the workout on screen, from that line, if any
  exercises  [{exId, name}] of the last workout the coach had seen in this chat before the turn; when it had
             seen none, the workout from training.* (the one on screen, else that day's): today's plan, not
             necessarily the plan at the time (ex_from: "db")
  cost_usd   what Claude cost for the turn (traces.llm_calls; 0 before costs were recorded, 2026-11-05)
  label      what Claude did: {"kind": "change", "doc_id", "ops"} for a change_workout write, else
             {"kind": "other", "tools": [...]} (nothing the router should answer)
"""
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

OUT = Path(__file__).resolve().parent / 'cases.jsonl'
LINE = re.compile(r'x(\d+) ([^:\n]+):')
TZ = ZoneInfo('America/Toronto')
SCREEN = re.compile(r'\(docId ([^)]+)\)')


def exercises_from(result):
    """A tool result (a JSON string) → (doc_id, [{exId, name}]) when it shows a workout's plan."""
    try:
        r = json.loads(result) if isinstance(result, str) else result
    except ValueError:
        return None, None
    if isinstance(r, dict) and isinstance(r.get('exercises'), list) and all('exId' in e for e in r['exercises']):
        doc = (r.get('path') or '').rsplit('/', 1)[-1] or r.get('docId')
        return doc, [{'exId': e['exId'], 'name': e.get('name', '')} for e in r['exercises']]
    if isinstance(r, dict) and isinstance(r.get('workout'), str):
        m = SCREEN.search(r['workout'])
        return (m.group(1) if m else None), [{'exId': 'x' + i, 'name': n.strip()} for i, n in LINE.findall(r['workout'])]
    return None, None


def main():
    c = psycopg.connect(os.environ['U'])
    turns = c.execute("""
        SELECT t.id, t.thread_id, t.at, t.user_text, t.messages, t.uid
        FROM traces.turns t WHERE t.user_text IS NOT NULL ORDER BY t.thread_id, t.at""").fetchall()
    calls = {}
    for turn_id, name, args, result in c.execute("""
            SELECT l.turn_id, tc.tool_name, tc.args, tc.result FROM traces.tool_calls tc
            JOIN traces.llm_calls l ON l.id = tc.llm_call_id ORDER BY l.turn_id, l.seq, tc.id"""):
        calls.setdefault(turn_id, []).append((name, args or {}, result))
    costs = dict(c.execute('SELECT turn_id, sum(cost_usd)::float FROM traces.llm_calls GROUP BY turn_id').fetchall())
    db = {}   # (uid, doc_id) and (uid, date) → [{exId, name}]
    for uid, doc_id, day, key, name in c.execute("""
            SELECT w.uid, w.doc_id, w.date, e.ex_key, e.typed_name FROM training.workouts w
            JOIN training.workout_exercises e ON e.workout_id = w.id ORDER BY w.id, e.position, e.id"""):
        for k in ((uid, doc_id), (uid, day)):
            names = db.setdefault(k, [])
            if key and all(x['name'] != name for x in names):
                names.append({'exId': key, 'name': name})
    seen, thread, n = {}, None, 0
    with open(OUT, 'w') as f:
        for turn_id, thread_id, at, text, messages, uid in turns:
            if thread_id != thread:
                thread, seen, last_doc = thread_id, {}, None
            raw = json.dumps(messages or [])
            m = SCREEN.search(raw.split('[Tracker app', 1)[1]) if '[Tracker app' in raw else None
            doc_id = m.group(1) if m else last_doc
            mine = calls.get(turn_id, [])
            writes = [a for name, a, _ in mine if name == 'change_workout' and a.get('write')]
            if writes:
                label = {'kind': 'change', 'doc_id': writes[-1].get('doc_id'),
                         'ops': [op for a in writes for op in a.get('ops', [])]}
            else:
                label = {'kind': 'other', 'tools': sorted({name for name, _, _ in mine})}
            target = label.get('doc_id') or doc_id
            ex, src = seen.get(target) or (seen[last_doc] if last_doc in seen else []), 'chat'
            if not ex:
                ex, src = db.get((uid, target)) or db.get((uid, at.astimezone(TZ).date())) or [], 'db'
            f.write(json.dumps({'id': turn_id, 'at': at.isoformat(), 'text': text, 'doc_id': target,
                                'exercises': ex, 'ex_from': src,
                                'cost_usd': round(costs.get(turn_id) or 0, 6), 'label': label},
                               ensure_ascii=False, default=str) + '\n')
            n += 1
            for name, a, result in mine:   # what the coach saw this turn is known before the next one
                d, ex = exercises_from(result)
                d = d or a.get('doc_id')
                if ex and d:
                    seen[d], last_doc = ex, d
    print(f'{n} cases → {OUT}')


if __name__ == '__main__':
    main()
