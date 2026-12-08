"""Tests for the chat traces (#241): the loader's parsing (no database needed) and, on a throwaway Postgres
(see tests/pg_testdb.py), migration 003, the load, ratings, retention and forgetting a user.
Every message here is made up."""

import json
import unittest
from collections import Counter

from pg_testdb import DatabaseTestCase
from wilo import traces_load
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


def threads(*owners):
    """{chat_id: thread docs} as Firestore holds them, for each (chat_id, uid): the thread doc, its turns (messages
    as a JSON string, like wilo/chat.py writes them) and its usage docs."""
    out = {}
    for chat_id, uid in owners or (('c1', 'u1'),):
        turns, usages = thread()
        out[chat_id] = {'thread': {'uid': uid, 'createdAt': '2026-06-01T10:00:00+00:00'},
                        'turns': [{'at': at, 'messages': json.dumps(msgs)} for at, msgs in turns.values()],
                        'usage': [{'uid': uid, 'at': at, 'calls': calls} for at, calls in usages.items()]}
    return out


class DatabaseTest(DatabaseTestCase):
    def counts(self):
        return self.conn.execute('SELECT (SELECT count(*) FROM traces.turns), (SELECT count(*) FROM traces.llm_calls), '
                                 '(SELECT count(*) FROM traces.tool_calls)').fetchone()

    def test_migration_applied(self):
        tables = {r[0] for r in self.conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'traces'")}
        self.assertEqual(tables, {'threads', 'turns', 'llm_calls', 'tool_calls', 'feedback'})
        self.assertTrue(self.conn.execute("SELECT 1 FROM schema_migrations WHERE version = '003_traces'").fetchone())

    def test_load_is_idempotent(self):
        out = []
        report = traces_load.load(self.conn, threads(), out=out.append)
        self.assertEqual(self.counts(), (5, 6, 3))  # 5 turns (one a refusal), 6 calls, 3 tool calls
        self.assertEqual(self.conn.execute('SELECT id, uid FROM traces.threads').fetchall(), [('c1', 'u1')])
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
        report = traces_load.load(self.conn, threads(), out=lambda _: None)
        self.assertEqual(self.counts(), (5, 6, 3))
        self.assertEqual(report['added'], {})

    def test_tool_calls_parsed(self):
        traces_load.load(self.conn, threads(), out=lambda _: None)
        rows = self.conn.execute('SELECT t.tool_name, t.args, t.result, t.error, c.seq FROM traces.tool_calls t '
                                 'JOIN traces.llm_calls c ON c.id = t.llm_call_id ORDER BY t.id').fetchall()
        self.assertEqual(rows, [('recent_workouts', {'n': 3}, '[...]', None, 0),
                                ('offer_choices', {'options': ['A', 'B']}, 'shown', None, 0),  # result from the next turn
                                ('get_workout', {}, None, 'no workout', 0)])

    def test_spend_and_usage_are_queries(self):
        """chat_spend and chat_usage aren't tables: a user's spend and a day's requests come from the traces."""
        traces_load.load(self.conn, threads(('c1', 'u1'), ('c2', 'u2')), out=lambda _: None)
        spend = dict(self.conn.execute('SELECT uid, sum(cost_usd) FROM traces.llm_calls GROUP BY uid').fetchall())
        _, usages = thread()
        self.assertAlmostEqual(float(spend['u1']), sum(call_cost(c) for cs in usages.values() for c in cs))
        per_day = self.conn.execute("SELECT uid, (at AT TIME ZONE 'UTC')::date::text, count(*) FROM traces.turns "
                                    "WHERE uid = 'u1' GROUP BY 1, 2 ORDER BY 2").fetchall()
        self.assertEqual(per_day, [('u1', '2026-06-01', 1), ('u1', '2026-11-01', 4)])

    def test_feedback(self):
        feedback = {'c1': {'uid': 'u1', 'chatId': 'c1', 'rating': 'great', 'note': ' nice ', 'at': '2026-11-01T10:10:00Z'},
                    'c2': {'uid': 'u2', 'chatId': 'c2', 'rating': 'meh', 'at': '2026-11-01T10:10:00Z'}}
        report = traces_load.load(self.conn, {}, feedback, out=lambda _: None)
        self.assertEqual(report['issues'], {'ratings with no uid, rating or time (skipped)': 1})
        self.assertEqual(self.conn.execute('SELECT thread_id, uid, rating, note FROM traces.feedback').fetchall(),
                         [('c1', 'u1', 'great', 'nice')])
        feedback['c1'].update(rating='good')  # rated again: updated, not added
        traces_load.load(self.conn, {}, feedback, out=lambda _: None)
        self.assertEqual(self.conn.execute('SELECT rating FROM traces.feedback').fetchall(), [('good',)])

    def test_retention_keeps_numbers(self):
        feedback = {'c1': {'uid': 'u1', 'rating': 'bad', 'note': 'too long', 'at': '2026-01-01T10:00:00Z'}}
        traces_load.load(self.conn, threads(), feedback, out=lambda _: None)
        before = self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone()
        self.conn.execute("UPDATE traces.turns SET at = now() - interval '200 days' WHERE source_key LIKE '2026-11-01T10:00%'")
        self.conn.execute("UPDATE traces.llm_calls c SET at = t.at FROM traces.turns t WHERE t.id = c.turn_id")
        self.conn.execute("UPDATE traces.turns SET at = now() WHERE source_key NOT LIKE '2026-11-01T10:00%'")
        self.conn.execute("UPDATE traces.llm_calls c SET at = t.at FROM traces.turns t WHERE t.id = c.turn_id")
        self.conn.execute("UPDATE traces.feedback SET at = now() - interval '200 days'")
        n = self.conn.execute('SELECT traces.expire_content(180)').fetchone()[0]
        self.assertEqual(n, 1)
        old = self.conn.execute("SELECT user_text, messages, route FROM traces.turns WHERE source_key LIKE '2026-11-01T10:00%'").fetchone()
        self.assertEqual(old, (None, None, 'claude'))
        self.assertEqual(self.conn.execute("SELECT args, result FROM traces.tool_calls WHERE tool_name = 'recent_workouts'").fetchone(),
                         (None, None))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM traces.tool_calls WHERE args IS NOT NULL").fetchone()[0], 2)
        self.assertEqual(self.conn.execute('SELECT sum(input_tokens), sum(cost_usd) FROM traces.llm_calls').fetchone(), before)
        self.assertEqual(self.conn.execute('SELECT rating, note FROM traces.feedback').fetchone(), ('bad', None))
        traces_load.load(self.conn, threads(), out=lambda _: None)  # a reload doesn't bring the text back
        self.assertIsNone(self.conn.execute("SELECT user_text FROM traces.turns WHERE source_key LIKE '2026-11-01T10:00%'").fetchone()[0])

    def test_reload_keeps_an_expired_note_expired(self):
        feedback = {'c1': {'uid': 'u1', 'rating': 'bad', 'note': 'too long', 'at': '2026-01-01T10:00:00Z'}}
        traces_load.load(self.conn, {}, feedback, out=lambda _: None)
        self.conn.execute('SELECT traces.expire_content(1)')
        traces_load.load(self.conn, {}, feedback, out=lambda _: None)
        self.assertIsNone(self.conn.execute('SELECT note FROM traces.feedback').fetchone()[0])

    def test_forget_user(self):
        traces_load.load(self.conn, threads(('c1', 'u1'), ('c2', 'u2')), out=lambda _: None)
        self.conn.execute("DELETE FROM traces.turns WHERE uid = 'u1'")
        for table in ('turns', 'llm_calls', 'tool_calls'):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM traces.{table} WHERE uid = 'u1'").fetchone()[0], 0)
        self.assertEqual(self.counts(), (5, 6, 3))  # u2's are all there


if __name__ == '__main__':
    unittest.main()
