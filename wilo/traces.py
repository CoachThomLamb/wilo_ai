"""
Chat traces on Postgres (#241, migrations/003_traces.sql, 006): one coach chat request as rows. Shared by the live
chat (wilo/chat.py, with WILO_DATABASE_URL set) and the one-time Firestore loader (wilo/traces_load.py), so a turn
is stored the same way whichever wrote it.

    user_text(messages)                       what the user typed, the tracker's context line stripped
    tool_results(messages)                    tool_use id -> (content, is_error), across a thread
    turn_rows(messages, usage, results, ...)  one turn -> (turn fields, [(llm call fields, [tool call fields])])
    insert_calls(conn, turn_id, uid, at, calls)   the llm_calls and tool_calls rows of one turn
"""

import json
import re

from wilo.token_cost import call_cost

TRACKER_LINE = re.compile(r'^\[Tracker app[^\]]*\]\s*')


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
    """One turn -> (turn fields, [(llm call fields, [tool call fields])]). usage: {'calls': [what chat.turn() returns
    per model call]}. The n-th assistant message is the n-th call."""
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


def insert_calls(conn, turn_id, uid, at, calls, request_model=None):
    """turn_rows()'s calls as traces.llm_calls and traces.tool_calls rows. Returns (Claude calls, tool calls)."""
    from psycopg.types.json import Jsonb
    n_llm = n_tools = 0
    for llm, tools in calls:
        call_id = conn.execute(
            'INSERT INTO traces.llm_calls (turn_id, uid, seq, at, request_model, response_model, finish_reason, '
            'input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id',
            [turn_id, uid, llm['seq'], at, request_model, llm['response_model'], llm['finish_reason'],
             llm['input_tokens'], llm['output_tokens'], llm['cache_read_tokens'], llm['cache_write_tokens'],
             llm['cost_usd']]).fetchone()[0]
        n_llm += 1
        for t in tools:
            conn.execute(
                'INSERT INTO traces.tool_calls (llm_call_id, uid, tool_name, tool_call_id, args, result, error) '
                'VALUES (%s, %s, %s, %s, %s, %s, %s)',
                [call_id, uid, t['tool_name'], t['tool_call_id'], Jsonb(t['args']) if t['args'] is not None else None,
                 Jsonb(t['result']) if t['result'] is not None else None, t['error']])
            n_tools += 1
    return n_llm, n_tools
