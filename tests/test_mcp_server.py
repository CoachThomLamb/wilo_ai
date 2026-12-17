"""Tests for wilo/mcp_server.py: the tools as Claude calls them, through the MCP layer. Workouts and the profile on a
throwaway Postgres (see tests/pg_testdb.py); todos, days and events on a fake Firestore.

    .venv/bin/python -m unittest discover tests
"""

import asyncio
import json
import unittest

from mcp.server.mcpserver.exceptions import ToolError
from pg_testdb import DatabaseTestCase
from test_wilo_data import FakeDB, MINIMAL, done

from wilo import mcp_server as srv

ME, OTHER = 'thom', 'someone-else'
TOOLS = {'coaching_method', 'get_profile', 'update_profile', 'workout_schema', 'current_workout', 'training_summary',
         'recent_workouts', 'get_workout',
         'exercise_history', 'exercise_names', 'assign_workout', 'change_workout', 'reopen_workout', 'delete_workout',
         'list_todos', 'add_todo', 'update_todo', 'delete_todo', 'get_day', 'recent_days', 'update_day',
         'list_events', 'add_event', 'update_event', 'delete_event'}


def call(tool, **args):
    """Call a tool the way an MCP client does and return its JSON result."""
    res = asyncio.run(srv.server.call_tool(tool, args))
    if res.is_error:
        raise AssertionError(f'{tool} errored: {res.content}')
    return getattr(res, 'structured_content', None) or json.loads(res.content[0].text)


class ServerTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.seed({(ME, 'a'): done('Bench press', [{'lbs': 135, 'reps': 10, 'done': True}], '2026-10-01T00:00:00Z'),
                   (OTHER, 'b'): done('Bench press', [{'lbs': 225, 'reps': 5, 'done': True}], '2026-10-02T00:00:00Z')})
        self.db = FakeDB()
        self.uid = ME
        self._saved = srv.db, srv.store, srv.current_uid
        srv.db, srv.store, srv.current_uid = (lambda: self.db), (lambda: self.conn), (lambda: self.uid)

    def tearDown(self):
        srv.db, srv.store, srv.current_uid = self._saved

    def workouts(self):
        return self.conn.execute('SELECT uid, doc_id, name FROM training.workouts ORDER BY id').fetchall()

    def test_tools_listed_and_none_take_a_uid(self):
        tools = asyncio.run(srv.server.list_tools())
        self.assertEqual({t.name for t in tools}, TOOLS)
        for t in tools:
            schema = getattr(t, 'input_schema', None) or getattr(t, 'inputSchema', {})
            with self.subTest(t.name):
                self.assertNotIn('uid', json.dumps(schema).lower())

    def test_schema_tool_returns_the_shapes_the_write_tools_take(self):
        self.assertEqual(sorted(call('workout_schema')), ['exercise', 'op'])

    def test_coaching_method_returns_the_method_file(self):
        self.assertEqual(call('coaching_method')['method'], (srv.HERE / 'coach.md').read_text())

    def test_server_points_to_the_method_and_tools_carry_no_coaching(self):
        # coach.md is the only place that says how to coach (it's served by coaching_method)
        self.assertIn('coaching_method', srv.INSTRUCTIONS)
        tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
        for name, tool in tools.items():
            with self.subTest(name):
                self.assertNotIn('approve', tool.description)
                self.assertNotIn('Thom', tool.description)

    def test_reads_act_on_current_user_only(self):
        self.assertEqual([h['sets'][0]['lbs'] for h in call('exercise_history', name='bench')['history']], [135])
        self.uid = OTHER
        self.assertEqual([h['sets'][0]['lbs'] for h in call('exercise_history', name='bench')['history']], [225])
        self.assertEqual([n['name'] for n in call('exercise_names')['names']], ['Bench press'])

    def test_short_answers_are_text_for_the_current_user(self):
        saved, srv._today = srv._today, (lambda: '2026-10-05')
        try:
            self.assertIn('Bench press 10@135', call('training_summary')['summary'])
            self.uid = OTHER
            self.assertIn('Bench press 5@225', call('training_summary')['summary'])
            self.assertEqual(call('current_workout')['workout'], 'nothing in progress or planned for 2026-10-05')
        finally:
            srv._today = saved

    def test_get_workout_found_and_not_found(self):
        a, b = (self.conn.execute('SELECT id FROM training.workouts WHERE doc_id = %s', [k]).fetchone()[0] for k in 'ab')
        self.assertEqual(call('get_workout', workout_id=a)['id'], a)
        self.assertFalse(call('get_workout', workout_id=b)['ok'])  # b is OTHER's

    def test_recent_workouts_by_status(self):
        self.assertEqual([w['exercises'][0]['name'] for w in call('recent_workouts', status='done')['workouts']],
                         ['Bench press'])
        self.assertEqual(call('recent_workouts', status='planned')['workouts'], [])

    def test_assign_is_a_dry_run_by_default(self):
        before = self.workouts()
        out = call('assign_workout', **MINIMAL)
        self.assertTrue(out['ok'] and out['dryRun'])
        self.assertEqual(self.workouts(), before)

    def test_assign_write_lands_under_current_user(self):
        self.uid = OTHER
        before = self.workouts()
        out = call('assign_workout', **MINIMAL, write=True)
        self.assertTrue(out['ok'])
        self.assertEqual([w[0] for w in self.workouts()], [w[0] for w in before] + [OTHER])
        self.assertEqual(self.conn.execute('SELECT uid FROM training.workouts WHERE id = %s', [out['id']]).fetchone()[0], OTHER)

    def test_assign_rejects_invalid_workout(self):
        with self.assertRaisesRegex(ToolError, 'name'):
            asyncio.run(srv.server.call_tool('assign_workout', {**MINIMAL, 'exercises': [{'sets': []}], 'write': True}))

    def test_change_is_a_dry_run_by_default_then_writes(self):
        w = call('assign_workout', **MINIMAL, write=True)
        ex = w['exercises'][0]['id']
        name = lambda: call('get_workout', workout_id=w['id'])['exercises'][0]['name']
        ops = [{'op': 'set', 'exercise_id': ex, 'name': 'front squat'}]
        out = call('change_workout', workout_id=w['id'], ops=ops)
        self.assertTrue(out['ok'] and out['dryRun'])
        self.assertEqual(out['exercises'], [{'id': ex, 'name': 'front squat', 'sets': 1}])
        self.assertEqual(name(), 'squats')
        self.assertTrue(call('change_workout', workout_id=w['id'], ops=ops, write=True)['ok'])
        self.assertEqual(name(), 'front squat')

    def test_recent_workouts_is_capped_at_7(self):
        self.seed({(ME, f'd{i}'): done('x', [{'reps': 1, 'done': True}], f'2026-10-1{i}T00:00:00Z') for i in range(10)})
        self.assertEqual(len(call('recent_workouts', status='done', limit=12)['workouts']), 7)

    def test_bad_status_is_rejected_by_mcp(self):
        with self.assertRaises(ToolError):
            asyncio.run(srv.server.call_tool('recent_workouts', {'status': 'completed'}))

    def test_todos_round_trip_for_current_user_only(self):
        tid = call('add_todo', text='stretch', due='2026-10-12 07:00')['docId']
        self.assertTrue(f'users/{ME}/todos/{tid}' in self.db.store)  # no dry run: saved straight away
        self.assertEqual([t['text'] for t in call('list_todos')['todos']], ['stretch'])
        self.assertTrue(call('update_todo', doc_id=tid, done=True)['todo']['done'])
        self.assertEqual(call('list_todos')['todos'], [])
        self.uid = OTHER
        self.assertFalse(call('delete_todo', doc_id=tid)['ok'])
        self.uid = ME
        self.assertTrue(call('delete_todo', doc_id=tid)['ok'])

    def test_days_default_to_today_for_current_user_only(self):
        today = srv._today()
        self.assertFalse(call('get_day')['exists'])
        self.assertTrue(call('update_day', retro='Solid day.', tomorrow=['email first'])['ok'])
        self.assertEqual(self.db.store[f'users/{ME}/days/{today}']['retro'], 'Solid day.')
        self.assertEqual(call('get_day', date=today)['day']['tomorrow'], ['email first'])
        self.assertEqual([d['date'] for d in call('recent_days')['days']], [today])
        self.uid = OTHER
        self.assertEqual(call('recent_days')['days'], [])

    def test_events_round_trip_for_current_user_only(self):
        today = srv._today()
        eid = call('add_event', date=today, text='dentist', time='14:00')['docId']
        self.assertIn(f'users/{ME}/events/{eid}', self.db.store)  # no dry run: saved straight away
        self.assertEqual([e['text'] for e in call('list_events')['events']], ['dentist'])  # default: from today
        self.assertEqual(call('update_event', doc_id=eid, time='')['event'].get('time'), None)
        self.uid = OTHER
        self.assertEqual(call('list_events')['events'], [])
        self.assertFalse(call('delete_event', doc_id=eid)['ok'])
        self.uid = ME
        self.assertTrue(call('delete_event', doc_id=eid)['ok'])

    def test_profile_is_a_dry_run_by_default_and_per_user(self):
        self.assertFalse(call('get_profile')['exists'])
        dry = call('update_profile', preferences='- no cues')
        self.assertTrue(dry['dryRun'])
        self.assertFalse(call('get_profile')['exists'])
        call('update_profile', preferences='- no cues', write=True)
        self.assertEqual(call('get_profile')['profile']['preferences'], '- no cues')
        self.uid = OTHER
        self.assertFalse(call('get_profile')['exists'])


if __name__ == '__main__':
    unittest.main()
