"""Tests for the chat traces (#241): the loader's parsing (no database needed) and, on a throwaway Postgres
(WILO_TEST_DATABASE_URL, see tests/pg_fake.py), migration 004, the load, retention and forgetting a user.
Every message here is made up."""

import json
import os
import unittest
from collections import Counter

from wilo import traces_load
from wilo.token_cost import call_cost

URL = os.environ.get('WILO_TEST_DATABASE_URL')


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
        self.assertEqual(traces_load.user_text([{'role': 'user', 'content': '[Tracker app, not typed by the user: x]\nhey'}]), 'hey')
        self.assertEqual(traces_load.user_text([{'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'a', 'content': 'shown'}, {'type': 'text', 'text': 'Yes'}]}]), 'Yes')
        self.assertIsNone(traces_load.user_text(None))

    def test_calls_and_tools(self):
        turns, usages = thread()
        msgs = [m for _, ms in turns.values() for m in ms]
        results = traces_load.tool_results(msgs)
        issues = Counter()
        turn, calls = traces_load.turn_rows(turns['0001'][1], {'calls': usages['2026-11-01T10:00:00+00:00']}, results, issues)
        self.assertEqual(turn['user_text'], 'plan my day')
        self.assertEqual([c['finish_reason'] for c, _ in calls], ['tool_use', 'end_turn'])
        self.assertEqual(calls[0][0]['cache_write_tokens'], 500)
        self.assertAlmostEqual(calls[0][0]['cost_usd'], call_cost(usages['2026-11-01T10:00:00+00:00'][0]))
        self.assertEqual(calls[0][1], [{'tool_name': 'recent_workouts', 'tool_call_id': 'tu1', 'args': {'n': 3},
                                        'result': '[...]', 'error': None}])
        _, calls = traces_load.turn_rows(turns['0002'][1], {'calls': usages['2026-11-01T10:05:00+00:00']}, results, issues)
        self.assertEqual([(t['tool_name'], t['result'], t['error']) for t in calls[0][1]],
                         [('offer_choices', 'shown', None), ('get_workout', None, 'no workout')])  # results from turn 3
        self.assertEqual(issues, Counter())

    def test_refusal_and_no_usage(self):
        turns, usages = thread()
        turn, calls = traces_load.turn_rows(None, {'calls': usages['2026-11-01T10:07:00+00:00']}, {}, Counter())
        self.assertEqual((turn['error'], turn['user_text'], len(calls), calls[0][1]), ('refusal', None, 1, []))
        turn, calls = traces_load.turn_rows(turns['0000'][1], None, {}, Counter())
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][0]['input_tokens'])


@unittest.skipUnless(URL, 'set WILO_TEST_DATABASE_URL to a throwaway Postgres')
class DatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from wilo import pg
        cls.conn = psycopg.connect(URL)
        pg.migrate(cls.conn)
        cls.conn.autocommit = True

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        self.conn.execute('TRUNCATE public.chat_threads, public.chat_turns, public.chat_thread_usage, '
                          'traces.turns, traces.llm_calls, traces.tool_calls RESTART IDENTITY')

    def seed(self, chat_id='c1', uid='u1'):
        from psycopg.types.json import Jsonb
        turns, usages = thread()
        self.conn.execute('INSERT INTO public.chat_threads (doc_id, data) VALUES (%s, %s)', [chat_id, Jsonb({'uid': uid})])
        for doc_id, (at, msgs) in turns.items():
            self.conn.execute('INSERT INTO public.chat_turns (chat_id, doc_id, data) VALUES (%s, %s, %s)',
                              [chat_id, doc_id, Jsonb({'at': at, 'messages': json.dumps(msgs)})])
        for at, calls in usages.items():
            self.conn.execute('INSERT INTO public.chat_thread_usage (chat_id, doc_id, data) VALUES (%s, %s, %s)',
                              [chat_id, at, Jsonb({'uid': uid, 'at': at, 'calls': calls})])

    def counts(self):
        return self.conn.execute('SELECT (SELECT count(*) FROM traces.turns), (SELECT count(*) FROM traces.llm_calls), '
                                 '(SELECT count(*) FROM traces.tool_calls)').fetchone()

    def test_migration_applied(self):
        tables = {r[0] for r in self.conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'traces'")}
        self.assertEqual(tables, {'turns', 'llm_calls', 'tool_calls'})
        self.assertTrue(self.conn.execute("SELECT 1 FROM schema_migrations WHERE version = '004_traces'").fetchone())

    def test_load_is_idempotent(self):
        self.seed()
        out = []
        report = traces_load.load(self.conn, out.append)
        self.assertEqual(self.counts(), (5, 6, 3))  # 5 turns (one a refusal), 6 calls, 3 tool calls
        self.assertEqual(report['issues'], {'turns with no usage (before #143)': 1})
        self.assertFalse(any('u1' in line or 'plan my day' in line for line in out))  # counts only
        cost = self.conn.execute('SELECT sum(cost_usd) FROM traces.llm_calls').fetchone()[0]
        _, usages = thread()
        self.assertAlmostEqual(float(cost), sum(call_cost(c) for cs in usages.values() for c in cs))
        route, text, err = self.conn.execute("SELECT route, user_text, error FROM traces.turns WHERE source_key = "
                                             "'2026-11-01T10:00:00+00:00'").fetchone()
        self.assertEqual((route, text, err), ('claude', 'plan my day', None))
        self.assertEqual(self.conn.execute("SELECT error FROM traces.turns WHERE source_key = '2026-11-01T10:07:00+00:00'"
                                           ).fetchone()[0], 'refusal')
        report = traces_load.load(self.conn, lambda _: None)
        self.assertEqual(self.counts(), (5, 6, 3))
        self.assertEqual(report['added'], {})

    def test_tool_calls_parsed(self):
        self.seed()
        traces_load.load(self.conn, lambda _: None)
        rows = self.conn.execute('SELECT t.tool_name, t.args, t.result, t.error, c.seq FROM traces.tool_calls t '
                                 'JOIN traces.llm_calls c ON c.id = t.llm_call_id ORDER BY t.id').fetchall()
        self.assertEqual(rows, [('recent_workouts', {'n': 3}, '[...]', None, 0),
                                ('offer_choices', {'options': ['A', 'B']}, 'shown', None, 0),  # result from the next turn
                                ('get_workout', {}, None, 'no workout', 0)])

    def test_retention_keeps_numbers(self):
        self.seed()
        traces_load.load(self.conn, lambda _: None)
        before = self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone()
        self.conn.execute("UPDATE traces.turns SET at = now() - interval '200 days' WHERE source_key LIKE '2026-11-01T10:00%'")
        self.conn.execute("UPDATE traces.llm_calls c SET at = t.at FROM traces.turns t WHERE t.id = c.turn_id")
        self.conn.execute("UPDATE traces.turns SET at = now() WHERE source_key NOT LIKE '2026-11-01T10:00%'")
        self.conn.execute("UPDATE traces.llm_calls c SET at = t.at FROM traces.turns t WHERE t.id = c.turn_id")
        n = self.conn.execute('SELECT traces.expire_content(180)').fetchone()[0]
        self.assertEqual(n, 1)
        old = self.conn.execute("SELECT user_text, messages, route FROM traces.turns WHERE source_key LIKE '2026-11-01T10:00%'").fetchone()
        self.assertEqual(old, (None, None, 'claude'))
        self.assertEqual(self.conn.execute("SELECT args, result FROM traces.tool_calls WHERE tool_name = 'recent_workouts'").fetchone(),
                         (None, None))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM traces.tool_calls WHERE args IS NOT NULL").fetchone()[0], 2)
        self.assertEqual(self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone(), before)
        traces_load.load(self.conn, lambda _: None)  # a reload doesn't bring the text back
        self.assertIsNone(self.conn.execute("SELECT user_text FROM traces.turns WHERE source_key LIKE '2026-11-01T10:00%'").fetchone()[0])

    def test_forget_user(self):
        self.seed('c1', 'u1')
        self.seed('c2', 'u2')
        traces_load.load(self.conn, lambda _: None)
        self.conn.execute("DELETE FROM traces.turns WHERE uid = 'u1'")
        for table in ('turns', 'llm_calls', 'tool_calls'):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM traces.{table} WHERE uid = 'u1'").fetchone()[0], 0)
        self.assertEqual(self.counts(), (5, 6, 3))  # u2's are all there
