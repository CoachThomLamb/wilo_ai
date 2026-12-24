"""Tests for the chat traces (#241): wilo/traces.py's parsing (no database needed) and, on a throwaway Postgres
(see tests/pg_testdb.py), migration 003, a chat stored the way wilo/chat.py stores it, spend, retention and
forgetting a user. Every message here is made up."""

import unittest
from collections import Counter
from datetime import datetime

from pg_testdb import DatabaseTestCase
from wilo import chat, traces
from wilo.token_cost import call_cost


def usage(i, o, read=0, write=0):
    return {'input_tokens': i, 'output_tokens': o, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': write}


def thread():
    """Turn 1: a tracker message, one tool call, then a reply. Turn 2: offer_choices ends the turn; turn 3 carries its
    result in front of the user's pick. Turn 4: a refusal (usage, no messages). Turn 0: before #143 (no usage)."""
    t0 = [{'role': 'user', 'content': 'old one'}, {'role': 'assistant', 'content': [{'type': 'text', 'text': 'hi'}]}]
    t1 = [{'role': 'user', 'content': '[Tracker app, not typed by the user: on Day page; workout Legs]\nplan my day'},
          {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': '...'},
                                            {'type': 'tool_use', 'id': 'tu1', 'name': 'recent_workouts', 'input': {'n': 3}}]},
          {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tu1', 'content': '[...]', 'is_error': False}]},
          {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Squats today.'}]}]
    t2 = [{'role': 'user', 'content': 'swap something'},
          {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'tu2', 'name': 'offer_choices',
                                             'input': {'options': ['A', 'B']}},
                                            {'type': 'tool_use', 'id': 'tu3', 'name': 'get_workout', 'input': {}}]}]
    t3 = [{'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tu2', 'content': 'shown'},
                                       {'type': 'tool_result', 'tool_use_id': 'tu3', 'content': 'no workout', 'is_error': True},
                                       {'type': 'text', 'text': 'A'}]},
          {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Done.'}]}]
    call = lambda stop, u: {'model': 'claude-sonnet-5-5', 'stop': stop, 'usage': u, 'tools': []}
    turns = {'0000': ('2026-06-01T10:00:00+00:00', t0),
             '0001': ('2026-11-01T10:00:00+00:00', t1),
             '0002': ('2026-11-01T10:05:00+00:00', t2),
             '0003': ('2026-11-01T10:06:00+00:00', t3)}
    usages = {'2026-11-01T10:00:00+00:00': [call('tool_use', usage(10, 20, 1000, 500)), call('end_turn', usage(5, 50, 1500))],
              '2026-11-01T10:05:00+00:00': [call('tool_use', usage(7, 30, 1500))],
              '2026-11-01T10:06:00+00:00': [call('end_turn', usage(3, 9, 1600))],
              '2026-11-01T10:07:00+00:00': [call('refusal', usage(4, 1, 1600))]}
    return turns, usages


class ParsingTest(unittest.TestCase):
    def test_user_text_strips_tracker_line(self):
        self.assertEqual(traces.user_text([{'role': 'user', 'content': '[Tracker app, not typed by the user: x]\nhey'}]), 'hey')
        self.assertEqual(traces.user_text([{'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'a', 'content': 'shown'}, {'type': 'text', 'text': 'Yes'}]}]), 'Yes')
        self.assertIsNone(traces.user_text(None))

    def test_calls_and_tools(self):
        turns, usages = thread()
        msgs = [m for _, ms in turns.values() for m in ms]
        results = traces.tool_results(msgs)
        issues = Counter()
        turn, calls = traces.turn_rows(turns['0001'][1], {'calls': usages['2026-11-01T10:00:00+00:00']}, results, issues)
        self.assertEqual(turn['user_text'], 'plan my day')
        self.assertEqual([c['finish_reason'] for c, _ in calls], ['tool_use', 'end_turn'])
        self.assertEqual(calls[0][0]['cache_write_tokens'], 500)
        self.assertAlmostEqual(calls[0][0]['cost_usd'], call_cost(usages['2026-11-01T10:00:00+00:00'][0]))
        self.assertEqual(calls[0][1], [{'tool_name': 'recent_workouts', 'tool_call_id': 'tu1', 'args': {'n': 3},
                                        'result': '[...]', 'error': None}])
        _, calls = traces.turn_rows(turns['0002'][1], {'calls': usages['2026-11-01T10:05:00+00:00']}, results, issues)
        self.assertEqual([(t['tool_name'], t['result'], t['error']) for t in calls[0][1]],
                         [('offer_choices', 'shown', None), ('get_workout', None, 'no workout')])  # results from turn 3
        self.assertEqual(issues, Counter())

    def test_refusal_and_no_usage(self):
        turns, usages = thread()
        turn, calls = traces.turn_rows(None, {'calls': usages['2026-11-01T10:07:00+00:00']}, {}, Counter())
        self.assertEqual((turn['error'], turn['user_text'], len(calls), calls[0][1]), ('refusal', None, 1, []))
        turn, calls = traces.turn_rows(turns['0000'][1], None, {}, Counter())
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][0]['input_tokens'])


def store(conn, *owners):
    """thread() for each (chat_id, uid), written the way wilo/chat.py writes a chat: its thread, then per request
    start_turn (before Claude runs) and save_turn (the messages and the model calls)."""
    turns, usages = thread()
    requests = {at: msgs for at, msgs in turns.values()}
    requests.update({at: None for at in usages if at not in requests})  # the refusal: calls, no messages
    for chat_id, uid in owners or (('c1', 'u1'),):
        conn.execute('INSERT INTO traces.threads (id, uid, created_at, context) VALUES (%s, %s, %s, %s)',
                     [chat_id, uid, datetime.fromisoformat('2026-06-01T10:00:00+00:00'), 'x'])
        history = []
        for at, msgs in sorted(requests.items()):
            when = datetime.fromisoformat(at)
            turn_id = chat.start_turn(conn, uid, chat_id, when, msgs[0]['content'] if msgs else 'hm')
            chat.save_turn(conn, uid, turn_id, when, history, msgs or [], usages.get(at, []))
            history += msgs or []


AT_10 = "at = '2026-11-01T10:00:00+00:00'"


class DatabaseTest(DatabaseTestCase):
    def counts(self):
        return self.conn.execute('SELECT (SELECT count(*) FROM traces.turns), (SELECT count(*) FROM traces.llm_calls), '
                                 '(SELECT count(*) FROM traces.tool_calls)').fetchone()

    def test_migration_applied(self):
        tables = {r[0] for r in self.conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'traces'")}
        self.assertEqual(tables, {'threads', 'turns', 'llm_calls', 'tool_calls', 'feedback'})
        self.assertTrue(self.conn.execute("SELECT 1 FROM schema_migrations WHERE version = '003_traces'").fetchone())

    def test_a_chat_is_stored(self):
        store(self.conn)
        self.assertEqual(self.counts(), (5, 6, 3))  # 5 turns (one a refusal), 6 calls, 3 tool calls
        self.assertEqual(self.conn.execute('SELECT id, uid FROM traces.threads').fetchall(), [('c1', 'u1')])
        cost = self.conn.execute('SELECT sum(cost_usd) FROM traces.llm_calls').fetchone()[0]
        _, usages = thread()
        self.assertAlmostEqual(float(cost), sum(call_cost(c) for cs in usages.values() for c in cs))
        route, text, err = self.conn.execute(f'SELECT route, user_text, error FROM traces.turns WHERE {AT_10}').fetchone()
        self.assertEqual((route, text, err), ('claude', 'plan my day', None))
        self.assertEqual(self.conn.execute("SELECT error, messages FROM traces.turns WHERE at = '2026-11-01T10:07:00+00:00'"
                                           ).fetchone(), ('refusal', None))

    def test_tool_calls_parsed(self):
        store(self.conn)
        rows = self.conn.execute('SELECT t.tool_name, t.args, t.result, t.error, c.seq FROM traces.tool_calls t '
                                 'JOIN traces.llm_calls c ON c.id = t.llm_call_id ORDER BY t.id').fetchall()
        # A result that only comes in the next request (offer_choices: the user's pick) isn't filled in afterwards:
        # save_turn stores a turn's tool calls when the turn ends. The pick is in the next turn's messages.
        self.assertEqual(rows, [('recent_workouts', {'n': 3}, '[...]', None, 0),
                                ('offer_choices', {'options': ['A', 'B']}, None, None, 0),
                                ('get_workout', {}, None, None, 0)])

    def test_spend_and_usage_are_queries(self):
        """chat_spend and chat_usage aren't tables: a user's spend and a day's requests come from the traces."""
        store(self.conn, ('c1', 'u1'), ('c2', 'u2'))
        _, usages = thread()
        self.assertAlmostEqual(chat.spent(self.conn, 'u1'), sum(call_cost(c) for cs in usages.values() for c in cs))
        per_day = self.conn.execute("SELECT uid, (at AT TIME ZONE 'UTC')::date::text, count(*) FROM traces.turns "
                                    "WHERE uid = 'u1' GROUP BY 1, 2 ORDER BY 2").fetchall()
        self.assertEqual(per_day, [('u1', '2026-06-01', 1), ('u1', '2026-11-01', 4)])

    def test_retention_keeps_numbers(self):
        store(self.conn)
        self.conn.execute("INSERT INTO traces.feedback (thread_id, uid, at, rating, note) "
                          "VALUES ('c1', 'u1', now() - interval '200 days', 'bad', 'too long')")
        before = self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone()
        old = self.conn.execute(f'SELECT id FROM traces.turns WHERE {AT_10}').fetchone()[0]
        self.conn.execute("UPDATE traces.turns SET at = CASE WHEN id = %s THEN now() - interval '200 days' ELSE now() END",
                          [old])
        self.conn.execute("UPDATE traces.llm_calls c SET at = t.at FROM traces.turns t WHERE t.id = c.turn_id")
        n = self.conn.execute('SELECT traces.expire_content(180)').fetchone()[0]
        self.assertEqual(n, 1)
        self.assertEqual(self.conn.execute('SELECT user_text, messages, route FROM traces.turns WHERE id = %s', [old]
                                           ).fetchone(), (None, None, 'claude'))
        self.assertEqual(self.conn.execute("SELECT args, result FROM traces.tool_calls WHERE tool_name = 'recent_workouts'").fetchone(),
                         (None, None))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM traces.tool_calls WHERE args IS NOT NULL").fetchone()[0], 2)
        self.assertEqual(self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone(), before)
        self.assertEqual(self.conn.execute('SELECT rating, note FROM traces.feedback').fetchone(), ('bad', None))

    def test_forget_user(self):
        store(self.conn, ('c1', 'u1'), ('c2', 'u2'))
        self.conn.execute("DELETE FROM traces.turns WHERE uid = 'u1'")
        for table in ('turns', 'llm_calls', 'tool_calls'):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM traces.{table} WHERE uid = 'u1'").fetchone()[0], 0)
        self.assertEqual(self.counts(), (5, 6, 3))  # u2's are all there


if __name__ == '__main__':
    unittest.main()
