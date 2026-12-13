"""How many "yes" turns a tap would have replaced (#254), from the logged chat (traces.*), local Postgres only.

    U=$(scripts/pg_local.sh url) .venv/bin/python ml/router/taps.py

A confirm turn: a short yes ("yes", "ok", "save it", "yes do it", up to 5 words) whose turn saved something
(a write=True call). For each, wilo/chips.py offer() runs on the turn before, as stored: if that turn ended on a
dry run, the user would have seen a button. Prints counts and dollars only (traces.llm_calls.cost_usd), never a
message.
"""
import os
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wilo import chips  # noqa: E402

YES = re.compile(r"^\s*(yes|ya|yeah|yep|yup|ok|okay|k|sure|do it|save|perfect|sounds good|go ahead|please|great|good"
                 r"|that works|correct|y)\b", re.I)


def same(a, b):
    """The same save, ignoring a plan's old-style "id" (assign_workout makes its own)."""
    strip = lambda x: {**x, 'workout': {k: v for k, v in x['workout'].items() if k != 'id'}} \
        if isinstance(x.get('workout'), dict) else x
    return a[0] == b[0] and strip(a[1]) == strip(b[1])


def confirm(text):
    return bool(text and YES.match(text) and len(text.split()) <= 5)


def main():
    c = psycopg.connect(os.environ['U'])
    total = float(c.execute('SELECT coalesce(sum(cost_usd), 0) FROM traces.llm_calls').fetchone()[0])
    cost = {t: float(x) for t, x in c.execute('SELECT turn_id, sum(cost_usd) FROM traces.llm_calls '
                                              'WHERE cost_usd IS NOT NULL GROUP BY 1')}
    writes = {}
    for turn_id, name, args in c.execute("""SELECT l.turn_id, tc.tool_name, tc.args FROM traces.tool_calls tc
            JOIN traces.llm_calls l ON l.id = tc.llm_call_id ORDER BY l.turn_id, l.seq, tc.id"""):
        writes.setdefault(turn_id, []).append((name, args or {}))
    turns = c.execute('SELECT id, thread_id, user_text, messages FROM traces.turns ORDER BY thread_id, at, id').fetchall()
    tally, dollars, prev = Counter(), Counter(), None
    for turn_id, thread, text, _ in turns:
        before, prev = prev, (turn_id, thread, _)
        mine = writes.get(turn_id, [])
        saved = [(n, {k: v for k, v in a.items() if k != 'write'}) for n, a in mine if n in chips.WRITE_TOOLS and a.get('write')]
        if not saved or not confirm(text):
            continue
        if not before or before[1] != thread:
            k = 'first turn of a chat (the offer was in an older one): no tap'
            tally[k] += 1
            if turn_id in cost:
                dollars[k] += cost[turn_id]
                tally[k + ' (priced)'] += 1
            continue
        chip = chips.offer(before[2] or [])
        more = len(saved) > 1 or any(n in chips.WRITE_TOOLS and not a.get('write') for n, a in mine)
        if chip and same((chip['tool'], chip['args']), saved[0]) and not more:
            k = 'a tap today: the turn before ended on that exact dry run'
        elif chip:
            k = 'a chip today, but Claude saved something else or more on the yes'
        elif more:
            k = 'no dry run before; the yes saved several things or drafted more'
        else:
            k = 'no dry run before; one save (a tap if Claude dry-ran when it offered)'
        tally[k] += 1
        if turn_id in cost:
            dollars[k] += cost[turn_id]
            tally[k + ' (priced)'] += 1
    n, priced = sum(v for k, v in tally.items() if not k.endswith('(priced)')), \
        sum(v for k, v in tally.items() if k.endswith('(priced)'))
    usd = sum(dollars.values())
    print(f'{n} confirm turns, {priced} with a cost: ${usd:.2f} = {100 * usd / total:.1f}% of ${total:.2f}')
    for k in sorted(k for k in tally if not k.endswith('(priced)')):
        p = tally[k + ' (priced)']
        print(f'{tally[k]:4}  ${dollars[k]:.2f} ({p} priced, ${dollars[k] / p if p else 0:.4f} each)  {k}')


if __name__ == '__main__':
    main()
