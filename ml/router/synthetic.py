"""Made-up messages (no real chat data) for trying a router classifier live, e.g. a new vendor's API.

    .venv/bin/python ml/router/synthetic.py --classifier jev     # TYPESAFE_API_KEY or ~/.config/wilo/typesafe_key
    .venv/bin/python ml/router/synthetic.py --classifier haiku   # ANTHROPIC_API_KEY or ~/.config/wilo/anthropic_key

Each case: a message and the ops it should become (None: it should go to Claude). Safe to commit and send.
"""
import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wilo import router  # noqa: E402

TODAY = date(2026, 12, 12)   # a Saturday
W = {'docId': 'demo', 'name': 'Upper', 'assignedFor': '2026-12-12', 'exercises': [
    {'exId': 'x1', 'name': 'Bench press', 'sets': [{'lbs': 135, 'reps': 5}] * 3},
    {'exId': 'x2', 'name': 'Seated rows', 'sets': [{'lbs': 100, 'reps': 10}] * 3},
    {'exId': 'x3', 'name': 'Meadows rows', 'sets': [{'lbs': 70, 'reps': 10}] * 3},
    {'exId': 'x4', 'name': 'Face pulls', 'sets': [{'lbs': 30, 'reps': 15}] * 2},
    {'exId': 'x5', 'name': 'Barbell curls', 'sets': [{'lbs': 50, 'reps': 10}] * 3},
    {'exId': 'x6', 'name': 'Tricep pushdowns', 'sets': [{'lbs': 40, 'reps': 12}] * 3},
]}
R = lambda x: [{'op': 'remove', 'exId': x}]
CASES = [
    # one clear change, said messily (the classifier's job)
    ('get rid of the meadows rose', R('x3')),
    ('ugh my elbow, no more curls today', R('x5')),
    ('skip the face poles im short on time', R('x4')),
    ('lets lose seated rose', R('x2')),
    ('can we not do tricep push downs', R('x6')),
    ('bench is gonna be 145 today', ('weight', 'x1', 145)),
    ('face pulls should be 35', ('weight', 'x4', 35)),
    ('go heavier on curls like 60', ('weight', 'x5', 60)),
    ('throw in one more set of bench', ('sets', 'x1', 4)),
    ('give me another set on face pulls', ('sets', 'x4', 3)),
    ('only 2 sets of seated rows', None),   # a target count, not "drop n": the coach
    ('do face pulls right after bench', [{'op': 'move', 'exId': 'x4', 'to': 1}]),
    ('curls before meadows rows pls', [{'op': 'move', 'exId': 'x5', 'to': 2}]),
    ('lets do pushdowns first', [{'op': 'move', 'exId': 'x6', 'to': 0}]),
    ('swap the barbell curls for hammer curls', ('replace', 'x5', 'Hammer curls')),
    ('do lat pulldowns instead of meadows rows', None),   # new name before the old one: no swap parse yet
    ('can we do this one on monday instead', [{'op': 'workout', 'assignedFor': '2026-12-14'}]),
    ('move it to tomorrow', [{'op': 'workout', 'assignedFor': '2026-12-13'}]),
    # not one clear change: the coach
    ('yes', None),
    ('ya do it', None),
    ('should I drop the meadows rows?', None),
    ('did 3 sets of bench at 135, felt easy', None),
    ('drop seated rows and add a set to bench', None),
    ('my shoulder feels weird on face pulls', None),
    ('what weight should I use for curls', None),
    ('make today easier', None),
    ('plan me a leg day for tomorrow', None),
    ('thanks wilo', None),
]


def ok(prop, want):
    got = prop and prop['ops']
    if want is None or isinstance(want, list):
        return got == want
    kind, ex, v = want
    if not got or len(got) != 1 or got[0].get('exId') != ex:
        return False
    if kind == 'weight':
        return {s['lbs'] for s in got[0]['fields']['sets']} == {v}
    if kind == 'sets':
        return len(got[0]['fields']['sets']) == v
    return got[0]['op'] == 'replace' and got[0]['exercise']['name'].lower() == v.lower()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--classifier', choices=['jev', 'haiku'])
    a = ap.parse_args()
    classify = None
    if a.classifier == 'jev':
        key = os.environ.get('TYPESAFE_API_KEY') or (Path.home() / '.config/wilo/typesafe_key').read_text().strip()
        classify = router.jev_classifier(key)
    elif a.classifier == 'haiku':
        import anthropic
        key = os.environ.get('ANTHROPIC_API_KEY') or (Path.home() / '.config/wilo/anthropic_key').read_text().strip()
        classify = router.haiku_classifier(anthropic.Anthropic(api_key=key))
    seen = {}

    def spy(text, workout, today):
        out = classify(text, workout, today)
        seen[text] = out
        return out
    right = 0
    for text, want in CASES:
        prop = router.route(text, W, TODAY, spy if classify else None)
        good = ok(prop, want)
        right += good
        c = seen.get(text, {})
        jev = c.get('_jev') or {}
        detail = ''
        if jev:
            detail = (f" one={jev['one_change']['noul']:.2f} intent={jev['intent']['choice']}"
                      f"@{jev['intent']['confidence']:.2f} ex={jev['exercise']['choice']}@{jev['exercise']['confidence']:.2f}")
        elif c:
            detail = ' ' + json.dumps({k: v for k, v in c.items() if not k.startswith('_')})
        print(f"{'ok ' if good else 'BAD'} {text!r:48} → {prop['say'] if prop else 'Claude'}{detail}")
    print(f'\n{right}/{len(CASES)} right')


if __name__ == '__main__':
    main()
