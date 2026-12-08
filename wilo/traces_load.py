"""
The traces loader (#241): fill traces.turns / llm_calls / tool_calls / feedback (migrations/003_traces.sql) from
the coach chat's Firestore docs. Its input is the docs themselves; wilo/pg_load.py reads them from Firestore:

    threads   {chat_id: {'thread': chat_threads/{id}, 'turns': [its turns docs], 'usage': [its usage docs]}}
    feedback  {chat_id: chat_feedback/{id}}

A turn's messages and its usage doc are written by the same request with the same `at` (wilo/chat.py), so they
join on (chat_id, at). Usage came in with #143, so older turns have no token counts; a refusal stores usage but no
messages. The n-th assistant message is the n-th call. A tool's result is the matching tool_result, which can sit
in the next turn (offer_choices, #246), so results are looked up across the whole thread.

Re-running adds only turns not loaded yet (unique on thread + `at`) and never brings back expired content.
It prints counts only, never text or uids. All history is route 'claude': the router (#255) doesn't exist yet.
"""

import json
import re
from collections import Counter
from datetime import datetime

from wilo.token_cost import call_cost

TRACKER_LINE = re.compile(r'^\[Tracker app[^\]]*\]\s*')
RATINGS = ('bad', 'good', 'great')


def user_text(messages):
    """What the user typed: the turn's first message, text blocks only, the tracker's context line stripped."""
    if not messages or messages[0].get('role') != 'user':
        return None
    content = messages[0].get('content')
    if isinstance(content, list):
        content = '\n'.join(b.get('text', '') for b in content if b.get('type') == 'text')
    return TRACKER_LINE.sub('', content or '').strip() or None


def tool_results(all_messages):
    """tool_use id -> (content, is_error), from every tool_result block in a thread."""
    out = {}
    for m in all_messages:
        if m.get('role') == 'user' and isinstance(m.get('content'), list):
            for b in m['content']:
                if b.get('type') == 'tool_result':
                    out[b.get('tool_use_id')] = (b.get('content'), bool(b.get('is_error')))
    return out


def _int(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def turn_rows(messages, usage, results, issues):
    """One turn -> (turn fields, [(llm call fields, [tool call fields])])."""
    calls = (usage or {}).get('calls') or []
    replies = [m for m in messages or [] if m.get('role') == 'assistant']
    if messages is not None and calls and len(calls) != len(replies) and not any(c.get('stop') == 'refusal' for c in calls):
        issues['calls and assistant messages differ in number'] += 1
    out = []
    for seq in range(max(len(calls), len(replies))):
        call = calls[seq] if seq < len(calls) else None
        reply = replies[seq] if seq < len(replies) else None
        llm = {'seq': seq, 'response_model': None, 'finish_reason': None, 'input_tokens': None, 'output_tokens': None,
               'cache_read_tokens': None, 'cache_write_tokens': None, 'cost_usd': None}
        if call:
            u = call.get('usage') or {}
            llm.update(response_model=call.get('model'), finish_reason=call.get('stop'),
                       input_tokens=_int(u.get('input_tokens')), output_tokens=_int(u.get('output_tokens')),
                       cache_read_tokens=_int(u.get('cache_read_input_tokens')),
                       cache_write_tokens=_int(u.get('cache_creation_input_tokens')),
                       cost_usd=call_cost(call) if u else None)
        tools = []
        for b in (reply or {}).get('content') or []:
            if isinstance(b, dict) and b.get('type') == 'tool_use':
                content, failed = results.get(b.get('id'), (None, False))
                if b.get('id') not in results:
                    issues['tool calls with no result'] += 1
                tools.append({'tool_name': b.get('name') or '?', 'tool_call_id': b.get('id'), 'args': b.get('input'),
                              'result': None if failed else content,
                              'error': (content if isinstance(content, str) else json.dumps(content)) if failed else None})
        out.append((llm, tools))
    refused = any(c.get('stop') == 'refusal' for c in calls)
    turn = {'user_text': user_text(messages), 'messages': messages, 'error': 'refusal' if refused else None}
    return turn, out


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
                for llm, tools in calls:
                    call_id = conn.execute(
                        'INSERT INTO traces.llm_calls (turn_id, uid, seq, at, response_model, finish_reason, '
                        'input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd) '
                        'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id',
                        [row[0], uid, llm['seq'], when, llm['response_model'], llm['finish_reason'], llm['input_tokens'],
                         llm['output_tokens'], llm['cache_read_tokens'], llm['cache_write_tokens'],
                         llm['cost_usd']]).fetchone()[0]
                    added['llm_calls'] += 1
                    for t in tools:
                        conn.execute(
                            'INSERT INTO traces.tool_calls (llm_call_id, uid, tool_name, tool_call_id, args, result, error) '
                            'VALUES (%s, %s, %s, %s, %s, %s, %s)',
                            [call_id, uid, t['tool_name'], t['tool_call_id'],
                             Jsonb(t['args']) if t['args'] is not None else None,
                             Jsonb(t['result']) if t['result'] is not None else None, t['error']])
                        added['tool_calls'] += 1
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
