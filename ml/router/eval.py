"""Score the router (#255) against what Claude actually did on the logged messages (ml/router/cases.jsonl).

    .venv/bin/python ml/router/eval.py                 # rules only, free
    .venv/bin/python ml/router/eval.py --classifier jev     # + Jev on what the rules pass (TYPESAFE_API_KEY,
                                                            or ~/.config/wilo/typesafe_key)
    .venv/bin/python ml/router/eval.py --classifier haiku   # or Haiku (ANTHROPIC_API_KEY or .../anthropic_key)

A proposal is right when it is the change Claude wrote (same op, same exercise, same number); "partial" when
Claude also made other changes in that turn; "wrong" otherwise. On turns where Claude changed nothing, any
proposal is a false alarm. Per-case results go to ml/router/results/ (gitignored).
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
    if p['op'] == 'set':
        mine, theirs = p['fields'].get('sets'), op['fields'].get('sets')
        if not isinstance(theirs, list) or not mine:
            return False
        # every field my sets set (lbs, reps, done) agrees with Claude's on at least half the sets
        hits = sum(all(str(m.get(k)) == str(t.get(k)) for k in ('lbs', 'reps') if m.get(k) not in ('', None))
                   for m, t in zip(mine, theirs))
        return hits >= max(1, len(theirs) // 2) and abs(len(mine) - len(theirs)) <= 1
    return False


def verdict(prop, label):
    if prop.get('read'):   # a lookup: right when Claude looked up that history too
        return 'right' if label['kind'] != 'change' and 'exercise_history' in label['tools'] else 'false alarm' \
            if label['kind'] != 'change' else 'wrong'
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
    ap.add_argument('--show', type=int, default=40, help='how many misses/wrongs to print')
    a = ap.parse_args()
    classify = None
    if a.classifier:
        import os
        if a.classifier == 'jev':
            key = os.environ.get('TYPESAFE_API_KEY') or (Path.home() / '.config/wilo/typesafe_key').read_text().strip()
            classify = router.jev_classifier(key)
        else:
            import anthropic
            key = os.environ.get('ANTHROPIC_API_KEY') or (Path.home() / '.config/wilo/anthropic_key').read_text().strip()
            classify = router.haiku_classifier(anthropic.Anthropic(api_key=key))
    referee = None
    if a.referee:
        import anthropic
        key = os.environ.get('ANTHROPIC_API_KEY') or (Path.home() / '.config/wilo/anthropic_key').read_text().strip()
        referee = router.haiku_referee(anthropic.Anthropic(api_key=key))
        ref_tokens = Counter()
        inner = referee

        def referee(text, workout, chips):
            out = inner(text, workout, chips)
            tally['haiku asked'] += 1
            ref_tokens['in'] += inner.usage.input_tokens
            ref_tokens['out'] += inner.usage.output_tokens
            return out
    cases = [json.loads(l) for l in open(HERE / 'cases.jsonl')]
    tally, rows, cost_tokens = Counter(), [], Counter()
    t0 = time.time()
    for c in cases:
        change = c['label']['kind'] == 'change'
        if not c['exercises']:
            tally['change, workout unknown' if change else 'other, workout unknown'] += 1
            continue
        if change and c['text'].strip().lower().rstrip('.!') in CONFIRM:
            tally['change by a typed yes (#254, not the router)'] += 1
            continue
        w = {'docId': c['doc_id'], 'name': '', 'exercises': [{**e, 'sets': 3} for e in c['exercises']]}
        today = datetime.fromisoformat(c['at']).astimezone(ZoneInfo('America/Toronto')).date()
        meta = {}

        def counted(text, workout, day):
            try:
                out = classify(text, workout, day)
            except Exception as err:
                tally[f'classifier error: {type(err).__name__}'] += 1
                raise
            meta.update(out)
            meta['_jev'] = out.get('_jev')
            for k, v in (out.get('_usage') or {}).items():
                if isinstance(v, int):
                    cost_tokens[k] += v
            return out
        if classify and len(' '.join(c['text'].split())) > 300:
            tally['over 300 characters: Claude without asking Jev'] += 1
        if referee:
            prop = router.route_refereed(c['text'], w, today, counted, referee)
        elif a.top:
            chips = router.route_top(c['text'], w, today, counted, a.top)
            best = [(verdict(p, c['label']), p) for p in chips]
            rank = {'right': 0, 'partial': 1, 'wrong': 2, 'false alarm': 3}
            best = sorted(best, key=lambda vp: rank[vp[0]])
            prop = best[0][1] if best else None
            tally[f'chips shown: {len(chips)}'] += 1
        else:
            prop = router.route(c['text'], w, today, counted if classify else None)
        v = verdict(prop, c['label']) if prop else ('missed' if change else 'passed to Claude')
        tally[('change: ' if change else 'other: ') + v] += 1
        rows.append({'id': c['id'], 'text': c['text'], 'verdict': v, 'proposal': prop, 'label': c['label'],
                     'classifier': {k: x for k, x in meta.items() if k not in ('_usage', '_raw')} or None,
                     **({'chips': [p['say'] for p in chips]} if a.top else {})})
    out = HERE / 'results' / f"{a.classifier or 'rules'}-{datetime.now():%Y%m%d-%H%M}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    for k in sorted(tally):
        print(f'{tally[k]:5}  {k}')
    if referee:
        print('haiku tokens:', dict(ref_tokens), f"≈ ${(ref_tokens['in'] * 0.10 + ref_tokens['out'] * 0.50) / 1e6:.3f}")
    if cost_tokens:
        print('classifier tokens:', dict(cost_tokens), f'({time.time() - t0:.0f}s)')
    shown = 0
    for r in rows:
        if r['verdict'] in ('wrong', 'false alarm', 'partial') and shown < a.show:
            shown += 1
            print(f"\n[{r['verdict']}] {r['text'][:120]!r}\n   router: {r['proposal']['say']} ({r['proposal']['rule']})"
                  f"\n   claude: {json.dumps(r['label'].get('ops') or r['label'].get('tools'))[:200]}")
    print(f'\n→ {out}')


if __name__ == '__main__':
    main()
