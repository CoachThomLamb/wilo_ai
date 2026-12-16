"""
The traces loader (#241): fill traces.turns / llm_calls / tool_calls / feedback (migrations/003_traces.sql) from
the coach chat's Firestore docs. Its input is the docs themselves; wilo/pg_load.py reads them from Firestore:

    threads   {chat_id: {'thread': chat_threads/{id}, 'turns': [its turns docs], 'usage': [its usage docs]}}
    feedback  {chat_id: chat_feedback/{id}}

A turn's messages and its usage doc are written by the same request with the same `at` (wilo/chat.py), so they
join on (chat_id, at). Usage came in with #143, so older turns have no token counts; a refusal stores usage but no
messages. The n-th assistant message is the n-th call. A tool's result is the matching tool_result, which can sit
in the next turn (offer_choices, #246), so results are looked up across the whole thread.

Each thread doc becomes a traces.threads row (its uid, createdAt and frozen context), so a chat open at cutover
carries on. Re-running adds only threads and turns not loaded yet (unique on thread + `at`) and never brings back
expired content.
It prints counts only, never text or uids. All history is route 'claude': the router (#255) doesn't exist yet.
"""

import json
from collections import Counter
from datetime import datetime

from wilo.traces import insert_calls, tool_results, turn_rows, user_text  # noqa: F401 (user_text: tests)

RATINGS = ('bad', 'fine', 'good', 'great')  # old Firestore feedback was bad/good/great


def _messages(turn):
    """A turn doc's messages: chat.py stores them as a JSON string (Firestore can't hold nested arrays)."""
    m = (turn or {}).get('messages')
    return json.loads(m) if isinstance(m, str) else m


def joined(thread):
    """One thread's turns and usage docs joined on `at`, oldest first: [(at, messages, usage, uid)]. The uid is the
    usage doc's, else the thread's."""
    by_at = {}
    for t in thread.get('turns') or []:
        if t.get('at'):
            by_at.setdefault(t['at'], [None, None])[0] = t
    for u in thread.get('usage') or []:
        if u.get('at'):
            by_at.setdefault(u['at'], [None, None])[1] = u
    owner = (thread.get('thread') or {}).get('uid')
    return [(at, _messages(t), u, (u or {}).get('uid') or owner) for at, (t, u) in sorted(by_at.items())]


def load(conn, threads, feedback=None, out=print):
    """Add every turn not loaded yet and upsert the ratings, in one transaction. Returns the counts it printed."""
    from psycopg.types.json import Jsonb
    issues, added = Counter(), Counter()
    with conn.transaction():
        for chat_id in sorted(threads):
            t = threads[chat_id].get('thread') or {}
            if t.get('uid') and t.get('createdAt'):
                if conn.execute('INSERT INTO traces.threads (id, uid, created_at, context) VALUES (%s, %s, %s, %s) '
                                'ON CONFLICT (id) DO NOTHING RETURNING id',
                                [chat_id, t['uid'], t['createdAt'], t.get('context')]).fetchone():
                    added['threads'] += 1
            turns = joined(threads[chat_id])
            results = tool_results(m for _, msgs, _, _ in turns for m in msgs or [])
            for at, messages, usage, uid in turns:
                if not uid:
                    issues['turns with no uid (skipped)'] += 1
                    continue
                if not usage:
                    issues['turns with no usage (before #143)'] += 1
                turn, calls = turn_rows(messages, usage, results, issues)
                when = datetime.fromisoformat(at.replace('Z', '+00:00'))
                row = conn.execute(
                    'INSERT INTO traces.turns (uid, thread_id, source_key, at, user_text, route, error, messages) '
                    "VALUES (%s, %s, %s, %s, %s, 'claude', %s, %s) ON CONFLICT (thread_id, source_key) DO NOTHING "
                    'RETURNING id',
                    [uid, chat_id, at, when, turn['user_text'], turn['error'],
                     Jsonb(messages) if messages is not None else None]).fetchone()
                if not row:
                    continue
                added['turns'] += 1
                n_llm, n_tools = insert_calls(conn, row[0], uid, when, calls)
                added['llm_calls'] += n_llm
                added['tool_calls'] += n_tools
        for chat_id, f in sorted((feedback or {}).items()):
            if not f.get('uid') or f.get('rating') not in RATINGS or not f.get('at'):
                issues['ratings with no uid, rating or time (skipped)'] += 1
                continue
            # A note nulled by expire_content() stays null when the same rating is loaded again.
            conn.execute(
                'INSERT INTO traces.feedback (thread_id, uid, at, rating, note) VALUES (%s, %s, %s, %s, %s) '
                'ON CONFLICT (thread_id) DO UPDATE SET uid = EXCLUDED.uid, at = EXCLUDED.at, rating = EXCLUDED.rating, '
                'note = CASE WHEN traces.feedback.at = EXCLUDED.at AND traces.feedback.note IS NULL THEN NULL '
                'ELSE EXCLUDED.note END',
                [chat_id, f['uid'], f['at'], f['rating'], (f.get('note') or '').strip() or None])
    totals = conn.execute(
        'SELECT (SELECT count(*) FROM traces.turns), (SELECT count(*) FROM traces.llm_calls), '
        '(SELECT count(*) FROM traces.tool_calls), (SELECT coalesce(sum(cost_usd), 0) FROM traces.llm_calls), '
        '(SELECT count(*) FROM traces.feedback)').fetchone()
    report = {'added': dict(added), 'turns': totals[0], 'llm_calls': totals[1], 'tool_calls': totals[2],
              'cost_usd': float(totals[3]), 'feedback': totals[4], 'issues': dict(issues)}
    out(f"added: {added['turns']} turns, {added['llm_calls']} Claude calls, {added['tool_calls']} tool calls")
    out(f"in traces: {totals[0]} turns, {totals[1]} Claude calls, {totals[2]} tool calls, ${float(totals[3]):.2f}, "
        f"{totals[4]} ratings")
    for k, n in sorted(issues.items()):
        out(f'  {k}: {n}')
    return report
