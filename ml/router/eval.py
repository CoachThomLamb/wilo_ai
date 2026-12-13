"""Score the router (#255) against what Claude actually did on the logged messages (ml/router/cases.jsonl).

    .venv/bin/python ml/router/eval.py                 # rules only, free
    .venv/bin/python ml/router/eval.py --classifier jev     # + Jev on what the rules pass (TYPESAFE_API_KEY,
                                                            or ~/.config/wilo/typesafe_key)
    .venv/bin/python ml/router/eval.py --classifier haiku   # or Haiku (ANTHROPIC_API_KEY or .../anthropic_key)

A proposal is right when it is the change Claude wrote (same op, same exercise, same number); "partial" when
Claude also made other changes in that turn; "wrong" otherwise. On turns where Claude changed nothing, any
proposal is a false alarm. A lookup (a read proposal) is right when Claude only read that turn and used a tool
that reads the same thing (READS); the $ saved is what Claude cost on the lookups caught right. Messages with no
workout known still go to the classifier, for lookups only. Per-case results go to ml/router/results/ (gitignored).
"""
import argparse
import difflib
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from wilo import router  # noqa: E402

HERE = Path(__file__).resolve().parent
READ_TOOLS = {'exercise_history', 'recent_workouts', 'recent_completed', 'recent_assigned', 'get_workout',
              'current_workout', 'training_summary', 'exercise_names'}
READS = {   # a read proposal's tool → the coach's tools that read the same thing
    'exercise_history': {'exercise_history'},
    'last_workout': {'recent_completed', 'recent_workouts', 'get_workout', 'training_summary'},
    'workout_count': {'recent_workouts', 'recent_completed', 'training_summary', 'exercise_names'},
    'day_workout': {'recent_assigned', 'recent_workouts', 'current_workout', 'get_workout', 'training_summary'},
}
TOTAL = 9.16   # Claude's bill on the logged turns, for the % saved


def lookup_turn(label):
    """Claude only read, then replied."""
    return label['kind'] != 'change' and bool(label['tools']) and set(label['tools']) <= READ_TOOLS


CONFIRM = {'yes', 'ya', 'yeah', 'yep', 'ok', 'okay', 'sure', 'do it', 'save it', 'yes please', 'sounds good', 'perfect'}


def same(p, op):
    if p['op'] == 'add' == op['op']:
        a, b = router._norm(p['exercise']['name']), router._norm(op['exercise'].get('name', ''))
        return difflib.SequenceMatcher(None, a, b).ratio() > 0.6 or a in b or b in a
    if p['op'] != op['op'] or p.get('exId') != op.get('exId'):
        return False
    if p['op'] == 'remove':
        return True
    if p['op'] == 'replace':
        a, b = router._norm(p['exercise']['name']), router._norm(op['exercise'].get('name', ''))
        return difflib.SequenceMatcher(None, a, b).ratio() > 0.7 or a in b or b in a
    if p['op'] == 'move':
        return p['to'] == op['to']
    if p['op'] == 'workout':
        return p.get('assignedFor') == op.get('assignedFor')
    if p['op'] == 'set' and 'sets' not in p['fields']:   # name, cue, custom field: the same value
        return all(str(v).lower() == str(op['fields'].get(k, '')).lower() for k, v in p['fields'].items())
    if p['op'] == 'set':
        mine, theirs = p['fields'].get('sets'), op['fields'].get('sets')
        if not isinstance(theirs, list) or not mine:
            return False
        # every field my sets set (lbs, reps, done) agrees with Claude's on at least half the sets
        theirs = [{**t, 'lbs': t.get('lbs', t.get('weight'))} for t in theirs]   # Claude sometimes wrote "weight"
        hits = sum(all(str(m.get(k)) == str(t.get(k)) for k in ('lbs', 'reps') if m.get(k) not in ('', None))
                   for m, t in zip(mine, theirs))
        # the cases don't know how many sets an exercise had: a weight-only change (no reps in my sets) keeps
        # whatever count it had, so only a change that sets reps or a count is held to Claude's count
        counted = any(m.get('reps') not in ('', None) for m in mine)
        return hits >= max(1, min(len(mine), len(theirs)) // 2) and (not counted or abs(len(mine) - len(theirs)) <= 1)
    return False


class CachedHttp:
    """An httpx.Client stand-in for jev_classifier: same request body → the answer from last time."""
    FILE = HERE / 'results' / 'jev_cache.jsonl'

    def __init__(self):
        import threading
        import httpx
        self.http, self.lock, self.hits, self.misses = httpx.Client(timeout=20), threading.Lock(), 0, 0
        self.FILE.parent.mkdir(exist_ok=True)
        self.seen = {}
        if self.FILE.exists():
            for line in open(self.FILE):
                k, v = json.loads(line)
                self.seen[k] = v

    def post(self, url, headers=None, json=None):
        import json as js
        key = js.dumps(json, sort_keys=True)
        if key in self.seen:
            self.hits += 1
            return _Reply(self.seen[key])
        r = self.http.post(url, headers=headers, json=json)
        r.raise_for_status()
        body = r.json()
        with self.lock:
            self.misses += 1
            self.seen[key] = body
            with open(self.FILE, 'a') as f:
                f.write(js.dumps([key, body]) + '\n')
        return _Reply(body)


class _Reply:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def workout_of(c):
    """The case's workout before the turn. Exercises read from training.* (ex_from "db") are today's plan, after
    the turn: an exercise Claude added in this turn is taken back out, or "add X" would look like X was there."""
    ex = c['exercises']
    if c.get('ex_from') == 'db' and c['label']['kind'] == 'change':
        added = {router._norm(op['exercise'].get('name', '')) for op in c['label']['ops'] if op['op'] == 'add'}
        ex = [e for e in ex if router._norm(e['name']) not in added]
    return {'docId': c['doc_id'], 'name': '', 'exercises': [{**e, 'sets': 3} for e in ex]}


def verdict(prop, label):
    if prop.get('read'):   # a lookup: right when Claude only read, with a tool that reads the same thing
        if label['kind'] == 'change':
            return 'wrong'
        return 'right' if lookup_turn(label) and set(label['tools']) & READS[prop['read']['tool']] else 'false alarm'
    if label['kind'] != 'change':
        return 'false alarm'
    ops = label['ops']
    if not all(any(same(p, op) for op in ops) for p in prop['ops']):
        # set-count changes: the cases don't know the sets before, so count them right when the exercise matches
        if all(p['op'] == 'set' and any(op['op'] == 'set' and op.get('exId') == p['exId'] for op in ops)
               and prop.get('rule', '').endswith(('add_sets', 'drop_sets')) for p in prop['ops']):
            return 'right' if len(ops) == len(prop['ops']) else 'partial'
        return 'wrong'
    return 'right' if len(ops) == len(prop['ops']) else 'partial'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--classifier', choices=['jev', 'haiku'], help='after the rules (default: rules only)')
    ap.add_argument('--referee', choices=['haiku'], help='Haiku picks among the top 3 chips when Jev is unsure')
    ap.add_argument('--top', type=int, default=0, help='score up to N chips per message (route_top)')
    ap.add_argument('--workers', type=int, default=10, help='calls at once')
    ap.add_argument('--cache', action='store_true', help='reuse Jev answers for the same request '
                    '(results/jev_cache.jsonl): reruns after a Python-only change cost nothing')
    ap.add_argument('--reads', action='store_true', help='print every lookup turn and read proposal')
    ap.add_argument('--show', type=int, default=40, help='how many misses/wrongs to print')
    a = ap.parse_args()
    import os
    classify = None
    if a.classifier:
        if a.classifier == 'jev':
            key = os.environ.get('TYPESAFE_API_KEY') or (Path.home() / '.config/wilo/typesafe_key').read_text().strip()
            classify = router.jev_classifier(key, http=CachedHttp() if a.cache else None)
        else:
            import anthropic
            key = os.environ.get('ANTHROPIC_API_KEY') or (Path.home() / '.config/wilo/anthropic_key').read_text().strip()
            classify = router.haiku_classifier(anthropic.Anthropic(api_key=key))
    referee = None
    if a.referee:
        import anthropic
        key = os.environ.get('ANTHROPIC_API_KEY') or (Path.home() / '.config/wilo/anthropic_key').read_text().strip()
        referee = router.haiku_referee(anthropic.Anthropic(api_key=key))
    cases = [json.loads(l) for l in open(HERE / 'cases.jsonl')]
    tally, rows, cost_tokens, ref_tokens = Counter(), [], Counter(), Counter()
    t0 = time.time()

    def one(c):
        """One case → (row or None, tally, classifier tokens, haiku tokens). Runs in a thread."""
        t, tok, ref = Counter(), Counter(), Counter()
        change = c['label']['kind'] == 'change'
        if not c['exercises'] and not classify:
            t['change, workout unknown' if change else 'other, workout unknown'] += 1
            return None, t, tok, ref
        if change and c['text'].strip().lower().rstrip('.!') in CONFIRM:
            t['change by a typed yes (#254, not the router)'] += 1
            return None, t, tok, ref
        w = workout_of(c)
        today = datetime.fromisoformat(c['at']).astimezone(ZoneInfo('America/Toronto')).date()
        meta, chips = {}, []

        def counted(text, workout, day):
            try:
                out = classify(text, workout, day)
            except Exception as err:
                t[f'classifier error: {type(err).__name__}'] += 1
                raise
            meta.update(out)
            for k, v in (out.get('_usage') or {}).items():
                if isinstance(v, int):
                    tok[k] += v
            return out

        def refereed(text, workout, ch):
            usage = []
            try:
                return referee(text, workout, ch, usage)
            except Exception as err:
                t[f'haiku error: {type(err).__name__}'] += 1
                raise
            finally:
                t['haiku asked'] += 1
                for u in usage:
                    ref['in'] += u.input_tokens
                    ref['out'] += u.output_tokens
        if classify and len(' '.join(c['text'].split())) > 300:
            t['over 300 characters: Claude without asking Jev'] += 1
        if referee:
            prop = router.route_refereed(c['text'], w, today, counted, refereed)
        elif a.top:
            chips = router.route_top(c['text'], w, today, counted, a.top)
            rank = {'right': 0, 'partial': 1, 'wrong': 2, 'false alarm': 3}
            best = sorted(((verdict(p, c['label']), p) for p in chips), key=lambda vp: rank[vp[0]])
            prop = best[0][1] if best else None
            t[f'chips shown: {len(chips)}'] += 1
        else:
            prop = router.route(c['text'], w, today, counted if classify else None)
        v = verdict(prop, c['label']) if prop else ('missed' if change else 'passed to Claude')
        if lookup_turn(c['label']):
            t['lookup turns'] += 1
            t['lookup: ' + v] += 1
            if v == 'right':
                t['$ saved (µ$)'] += round(c.get('cost_usd', 0) * 1e6)
        elif prop and prop.get('read'):
            t[f"read proposed on a non-lookup turn: {v}"] += 1
        t[('change: ' if change else 'other: ') + v] += 1
        row = {'id': c['id'], 'text': c['text'], 'verdict': v, 'proposal': prop, 'label': c['label'],
               'cost_usd': c.get('cost_usd', 0),
               'classifier': {k: x for k, x in meta.items() if k not in ('_usage', '_raw')} or None,
               **({'chips': [p['say'] for p in chips]} if a.top else {})}
        return row, t, tok, ref

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(a.workers) as pool:
        for i, (row, t, tok, ref) in enumerate(pool.map(one, cases), 1):
            if row:
                rows.append(row)
            tally.update(t)
            cost_tokens.update(tok)
            ref_tokens.update(ref)
            if i % 50 == 0 or i == len(cases):
                print(f'  {i}/{len(cases)} messages ({time.time() - t0:.0f}s)', flush=True)
    out = HERE / 'results' / f"{a.classifier or 'rules'}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    saved = tally.pop('$ saved (µ$)', 0) / 1e6
    for k in sorted(tally):
        print(f'{tally[k]:5}  {k}')
    print(f"lookups caught right: {tally['lookup: right']} of {tally['lookup turns']}; "
          f"read false alarms: {sum(v for k, v in tally.items() if k.startswith('read proposed') and 'false' in k)}; "
          f"$ saved {saved:.3f} = {saved / TOTAL:.1%} of ${TOTAL}")
    if referee:
        print('haiku tokens:', dict(ref_tokens), f"≈ ${(ref_tokens['in'] * 0.10 + ref_tokens['out'] * 0.50) / 1e6:.3f}")
    if cost_tokens:
        print('classifier tokens:', dict(cost_tokens), f'({time.time() - t0:.0f}s)')
    shown = 0
    for r in rows:
        if r['verdict'] in ('wrong', 'false alarm', 'partial') and shown < a.show and not a.reads:
            shown += 1
            print(f"\n[{r['verdict']}] {r['text'][:120]!r}\n   router: {r['proposal']['say']} ({r['proposal']['rule']})"
                  f"\n   claude: {json.dumps(r['label'].get('ops') or r['label'].get('tools'))[:200]}")
    if a.reads:   # every read proposal, and every lookup turn passed to Claude
        for r in rows:
            p = r['proposal'] or {}
            if p.get('read') or lookup_turn(r['label']):
                print(f"\n[{r['verdict']}] {r['text'][:140]!r}\n   router: {p.get('read')} "
                      f"jev={(r['classifier'] or {}).get('intent')}\n   claude: {r['label'].get('tools')} ${r['cost_usd']:.4f}")
    print(f'\n→ {out}')


if __name__ == '__main__':
    main()
