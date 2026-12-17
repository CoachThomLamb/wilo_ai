"""wilo/data.py's workouts and profile (#241): the coach's writes and reads on the rows, and the docs the tracker and
the short answers read. Past workouts are seeded as rows through the loader (tests/pg_testdb.py seed) from made-up
docs in the tracker's shape. On a throwaway Postgres (see tests/pg_testdb.py)."""

import asyncio
import json
from datetime import date

from mcp.server.mcpserver.exceptions import ToolError
from pg_testdb import DatabaseTestCase
from test_wilo_data import LEGS, MINIMAL, NOW, OTHER, UID, assign, done, real_shape
from wilo import data as wilo_data
from wilo import mcp_server as srv
from wilo import training


class PgTestCase(DatabaseTestCase):
    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]

    def ex(self, uid, doc_id, ex_key):
        """An exercise row's id by its workout's doc id and its ex_key (the tracker's exId)."""
        return self.conn.execute('SELECT we.id FROM training.workout_exercises we JOIN training.workouts w ON '
                                 'w.id = we.workout_id WHERE w.uid = %s AND w.doc_id = %s AND we.ex_key = %s',
                                 [uid, doc_id, ex_key]).fetchone()[0]

    def wid(self, uid, doc_id):
        return self.conn.execute('SELECT id FROM training.workouts WHERE uid = %s AND doc_id = %s',
                                 [uid, doc_id]).fetchone()[0]


class AssignTest(PgTestCase):
    def test_dry_run_writes_nothing_then_write_makes_the_rows(self):
        dry = assign(self.conn, UID, MINIMAL, write=False)
        self.assertEqual(dry, {'ok': True, 'dryRun': True, 'name': 'legs', 'date': '2026-10-06', 'status': 'planned',
                               'exercises': [{'name': 'squats', 'sets': 1}]})  # no ids: they were rolled back
        self.assertEqual([self.count(f'training.{t}') for t in ('workouts', 'edits')], [0, 0])
        out = wilo_data.assign(self.conn, UID, '2026-10-06', 'legs', [
            {'name': 'squats', 'cue': 'deep', 'sets': [{'reps': 8, 'lbs': 135}, {}]},
            {'name': 'plank', 'timed': True, 'tag_keys': ['Side'], 'sets': [{'seconds': 30, 'tags': {'Side': 'L'}}]}],
            True, NOW)
        squats, plank = [x['id'] for x in out['exercises']]
        self.assertEqual(out, {'ok': True, 'id': out['id'], 'name': 'legs', 'date': '2026-10-06', 'status': 'planned',
                               'exercises': [{'id': squats, 'name': 'squats', 'sets': 2},
                                             {'id': plank, 'name': 'plank', 'sets': 1}]})
        self.assertEqual(wilo_data.get(self.conn, UID, out['id']), {
            'id': out['id'], 'name': 'legs', 'date': '2026-10-06', 'status': 'planned', 'exercises': [
                {'id': squats, 'name': 'squats', 'cue': 'deep', 'sets': [
                    {'id': self.set_id(squats, 0), 'planned_lbs': 135, 'planned_reps': 8},
                    {'id': self.set_id(squats, 1)}]},
                {'id': plank, 'name': 'plank', 'timed': True, 'tag_keys': ['Side'], 'sets': [
                    {'id': self.set_id(plank, 0), 'planned_seconds': 30, 'planned_tags': {'Side': 'L'}}]}]})
        who = self.conn.execute('SELECT DISTINCT by, source, reason FROM training.edits').fetchall()
        self.assertEqual(who, [('wilo', 'chat', 'assign_workout')])
        # The tracker's doc: the plan with exIds, a timed set's seconds as its reps, the custom column.
        (doc,) = wilo_data.tracker_workouts(self.conn, UID)
        self.assertEqual([(x['exId'], x['sets']) for x in doc['exercises']], [
            ('x1', [{'lbs': 135, 'reps': 8, 'done': False}, {'lbs': '', 'reps': '', 'done': False}]),
            ('x2', [{'lbs': '', 'reps': 30, 'done': False, 'custom': 'L'}])])
        self.assertEqual(doc['exercises'][1]['custom_name'], 'Side')

    def set_id(self, ex_id, position):
        return self.conn.execute('SELECT id FROM training.sets WHERE workout_exercise_id = %s AND position = %s',
                                 [ex_id, position]).fetchone()[0]

    def test_postgres_refuses_what_the_columns_dont_take(self):
        out = wilo_data.assign(self.conn, UID, '2026-10-06', 'x', [{'name': 'x', 'rest_seconds': -5, 'sets': []}], True, NOW)
        self.assertFalse(out['ok'])
        self.assertIn('rest_seconds_check', out['errors'][0])  # the column's CHECK, not code
        self.assertIn('date', wilo_data.assign(self.conn, UID, 'tomorrow', 'x', [], True, NOW)['errors'][0])
        self.assertEqual(self.count('training.workouts'), 0)

    def test_a_repeat_is_refused_but_another_day_gets_its_own_doc_id(self):
        a = assign(self.conn, UID, {**MINIMAL, 'date': '2026-10-08'})
        b = assign(self.conn, UID, {**MINIMAL, 'date': '2026-10-10'})  # three days planned at once (#287)
        self.assertTrue(a['ok'] and b['ok'])
        doc_ids = [r[0] for r in self.conn.execute('SELECT doc_id FROM training.workouts ORDER BY id')]
        self.assertEqual(doc_ids[1], doc_ids[0] + '-2')
        self.assertIn('repeat', assign(self.conn, UID, {**MINIMAL, 'date': '2026-10-08'})['errors'][0])
        self.assertEqual(self.count('training.workouts'), 2)

    def test_writes_only_under_own_uid(self):
        assign(self.conn, OTHER, MINIMAL)
        self.assertEqual(self.conn.execute('SELECT uid FROM training.workouts').fetchall(), [(OTHER,)])


class ChangeTest(PgTestCase):
    def setUp(self):
        super().setUp()
        out = assign(self.conn, UID, LEGS)
        self.id = out['id']
        self.squat, self.curl, self.calf = [x['id'] for x in out['exercises']]

    def change(self, ops, write=True, uid=UID, **fields):
        return wilo_data.change(self.conn, uid, self.id, ops, write, NOW, **fields)

    def get(self):
        return wilo_data.get(self.conn, UID, self.id)

    def plan(self):
        return [(x['name'], x.get('status')) for x in self.get()['exercises']]

    def log_a_set(self):
        """The tracker ticks squat's first set (as the user) and the workout is in progress."""
        user = training.Who('user', 'tracker')
        sid = self.conn.execute('SELECT id FROM training.sets WHERE workout_exercise_id = %s AND position = 0',
                                [self.squat]).fetchone()[0]
        training.write(self.conn, user, 'set', sid, reps=5, lbs=135, done=True)
        training.write(self.conn, user, 'workout', self.id, status='in progress')

    def test_each_op(self):
        out = self.change([{'op': 'remove', 'exercise_id': self.curl},
                           {'op': 'move', 'exercise_id': self.calf, 'position': 0},
                           {'op': 'add', 'exercise': {'name': 'lunges', 'sets': [{'reps': 10}]}, 'position': 1},
                           {'op': 'set', 'exercise_id': self.calf, 'cue': 'slow', 'rest_seconds': 60, 'sets': [{'reps': 20}]}],
                          name='legs (knee)', day='2026-10-09')
        lunges = out['exercises'][1]['id']
        self.assertEqual(out['exercises'], [{'id': self.calf, 'name': 'calf raise', 'sets': 1},
                                            {'id': lunges, 'name': 'lunges', 'sets': 1},
                                            {'id': self.squat, 'name': 'squat', 'sets': 3}])
        self.assertEqual((out['name'], out['date']), ('legs (knee)', '2026-10-09'))
        w = self.get()
        self.assertEqual([(x['name'], x.get('status')) for x in w['exercises']],  # the removed one keeps its place
                         [('calf raise', None), ('leg curl', 'removed'), ('lunges', None), ('squat', None)])
        (listed,) = wilo_data.recent(self.conn, UID, 'planned', 5)  # taken out with nothing logged: not in a list
        self.assertEqual([x['name'] for x in listed['exercises']], ['calf raise', 'lunges', 'squat'])
        calf = w['exercises'][0]
        self.assertEqual((calf['cue'], calf['rest_seconds'], [s.get('planned_reps') for s in calf['sets']]),
                         ('slow', 60, [20]))  # its second planned set is no longer planned, so it's left out
        self.assertEqual(w['changes'], 1)  # one change_workout, one plan version for the tracker
        # The tracker gets a new exId for the new exercise and the plan in its new order.
        (doc,) = wilo_data.tracker_workouts(self.conn, UID)
        self.assertEqual([x['exId'] for x in doc['exercises']], ['x3', 'x4', 'x1'])
        # Clearing: a cue and rest_seconds set to None.
        self.change([{'op': 'set', 'exercise_id': self.calf, 'cue': None, 'rest_seconds': None}])
        calf = self.get()['exercises'][0]
        self.assertNotIn('cue', calf)
        self.assertNotIn('rest_seconds', calf)

    def test_dry_run_and_refusals_write_nothing(self):
        before = (self.get(), self.count('training.edits'))
        out = self.change([{'op': 'remove', 'exercise_id': self.squat},
                           {'op': 'add', 'exercise': {'name': 'lunges', 'sets': []}}], write=False)
        self.assertEqual((out['dryRun'], out['exercises']), (True, [
            {'id': self.curl, 'name': 'leg curl', 'sets': 2}, {'id': self.calf, 'name': 'calf raise', 'sets': 2},
            {'name': 'lunges', 'sets': 0}]))  # the new one has no id yet
        other = assign(self.conn, UID, {**MINIMAL, 'date': '2026-10-09'})['exercises'][0]['id']
        before = (self.get(), self.count('training.edits'))
        for label, ops, fields, why in (
                ('unknown exercise', [{'op': 'remove', 'exercise_id': 999999}], {}, 'not in this workout'),
                ("another workout's", [{'op': 'move', 'exercise_id': other, 'position': 0}], {}, 'not in this workout'),
                ('later op fails', [{'op': 'remove', 'exercise_id': self.squat},
                                    {'op': 'remove', 'exercise_id': self.squat}], {}, 'ops/1'),
                ('nothing', [], {}, 'nothing to change'),
                ('bad date', [], {'day': 'someday'}, 'date'),
                ('a column Postgres refuses', [{'op': 'set', 'exercise_id': self.squat, 'rest_seconds': -1}], {}, 'check')):
            with self.subTest(label):
                out = self.change(ops, **fields)
                self.assertFalse(out['ok'])
                self.assertIn(why, out['errors'][0])
        self.assertFalse(self.change([{'op': 'remove', 'exercise_id': self.squat}], uid=OTHER)['ok'])  # not theirs
        self.assertEqual((self.get(), self.count('training.edits')), before)

    def test_only_the_plan_is_changed(self):
        self.log_a_set()
        self.change([{'op': 'set', 'exercise_id': self.squat, 'sets': [{'lbs': 155, 'reps': 3}]}])
        squat = self.get()['exercises'][0]
        self.assertEqual([{k: v for k, v in s.items() if k != 'id'} for s in squat['sets']],
                         [{'planned_lbs': 155, 'planned_reps': 3, 'lbs': 135, 'reps': 5, 'done': True}])  # logged stays
        self.assertEqual(self.get()['status'], 'in progress')
        # An exercise the user added in the tracker is theirs.
        wilo_data.save_log(self.conn, UID, self.conn.execute('SELECT doc_id FROM training.workouts').fetchone()[0],
                           {'log': [{'exId': 'u-1', 'name': 'plank', 'sets': [{'reps': 30, 'done': True}]}]}, NOW)
        (mine,) = [x for x in self.get()['exercises'] if x['name'] == 'plank']
        self.assertEqual(mine['origin'], 'user')
        self.assertIn('not in this workout', self.change([{'op': 'remove', 'exercise_id': mine['id']}])['errors'][0])
        self.conn.execute("UPDATE training.workouts SET status = 'done'")
        self.assertIn('is done', self.change([{'op': 'remove', 'exercise_id': self.squat}])['errors'][0])

    def test_reopen_then_change(self):
        self.log_a_set()
        self.assertIn('not done', wilo_data.reopen(self.conn, UID, self.id, True, NOW)['errors'][0])
        self.conn.execute("UPDATE training.workouts SET status = 'done', finished_at = now(), rating = 'good'")
        self.assertTrue(wilo_data.reopen(self.conn, UID, self.id, False, NOW)['dryRun'])
        self.assertEqual(self.get()['status'], 'done')
        self.assertFalse(wilo_data.reopen(self.conn, OTHER, self.id, True, NOW)['ok'])
        self.assertEqual(wilo_data.reopen(self.conn, UID, self.id, True, NOW), {'ok': True, 'id': self.id, 'status': 'in progress'})
        w = self.get()
        self.assertEqual((w['status'], w['rating'], w['exercises'][0]['sets'][0]['done']), ('in progress', 'good', True))
        self.assertTrue(self.change([{'op': 'remove', 'exercise_id': self.squat}])['ok'])

    def test_delete_a_plan_but_not_logged_training(self):
        self.assertTrue(wilo_data.delete_workout(self.conn, UID, self.id, False)['dryRun'])
        self.assertFalse(wilo_data.delete_workout(self.conn, OTHER, self.id, True)['ok'])
        self.assertEqual(self.count('training.workouts'), 1)
        out = wilo_data.delete_workout(self.conn, UID, self.id, True)
        self.assertEqual([x['name'] for x in out['deleted']['exercises']], ['squat', 'leg curl', 'calf raise'])
        self.assertEqual([self.count(f'training.{t}') for t in ('workouts', 'workout_exercises', 'sets', 'edits')], [0] * 4)
        out = assign(self.conn, UID, LEGS)
        self.id, self.squat = out['id'], out['exercises'][0]['id']
        self.log_a_set()
        self.assertIn('logged sets', wilo_data.delete_workout(self.conn, UID, self.id, True)['errors'][0])


class ReadTest(PgTestCase):
    """The coach's reads, on rows shaped like the real data."""

    def setUp(self):
        super().setUp()
        plan, log = real_shape()
        base = {'plan': plan, 'diffs': [], 'exercises': plan}
        removed = [dict(x) for x in log]
        removed[3] = {**removed[3], 'removed': True}
        self.seed({
            (UID, 'legs'): {**base, 'name': 'legs', 'status': 'done', 'assignedFor': '2026-11-04',
                            'finishedAt': '2026-11-04T23:00:00Z', 'log': log},
            (UID, 'old'): {**base, 'name': 'old', 'status': 'done', 'assignedFor': '2026-10-01',
                           'finishedAt': '2026-10-01T23:00:00Z', 'log': log},
            (UID, 'next'): {**base, 'name': 'chest', 'status': 'planned', 'assignedFor': '2026-11-06', 'log': []},
            (UID, 'pushups'): done('Pushups ', [{'reps': 10, 'done': True}], '2026-10-02T22:36:00Z'),
            (OTHER, 'legs'): {**base, 'name': 'their legs', 'status': 'in progress', 'assignedFor': '2026-11-06',
                              'log': removed},
            (OTHER, 'pushups'): done('Push-ups', [{'reps': 99, 'done': True}], '2026-10-09T00:00:00Z'),
        })

    def test_summary_and_current(self):
        out = wilo_data.summary(self.conn, UID, '2026-11-05', 14).splitlines()
        self.assertEqual(out, ['2026-11-04 legs: Calf raises 2×10@60 | Leg press 10@90 10@180 10@270 (note: knee ok)'
                               ' | crane-plane 6 R | not done: Treadmill', 'planned: 2026-11-06 chest (3 exercises)'])
        ex = lambda k: self.ex(UID, 'next', k)
        self.assertEqual(wilo_data.current(self.conn, UID, '2026-11-06').splitlines(), [
            f'chest (workout {self.wid(UID, "next")}, 2026-11-06, planned)', f'{ex("x1")} Treadmill: plan 300s',
            f'{ex("x2")} Leg press: plan 10@90 3×10@200', f'{ex("x3")} crane-plane: plan 6 R 6 L'])
        self.assertEqual(wilo_data.current(self.conn, UID, '2026-11-05'), 'nothing in progress or planned for '
                         f'2026-11-05; next planned: 2026-11-06 chest (workout {self.wid(UID, "next")})')

    def test_current_in_progress_matches_the_log(self):
        # An exercise the user removed is out of the plan (status removed), so it isn't listed.
        ex = lambda k: self.ex(OTHER, 'legs', k)
        self.assertEqual(wilo_data.current(self.conn, OTHER, '2026-11-06').splitlines(), [
            f'their legs (workout {self.wid(OTHER, "legs")}, 2026-11-06, in progress)',
            f'{ex("x1")} Treadmill: plan 300s | done none',
            f'{ex("x2")} Leg press: plan 10@90 3×10@200 | done 10@90 10@180 10@270 (note: knee ok)',
            f'{ex("u-a1")} Calf raises (added by the user): done 2×10@60'])

    def test_recent_and_get(self):
        ids = {k: self.wid(UID, k) for k in ('next', 'legs', 'pushups', 'old')}
        self.assertEqual([w['id'] for w in wilo_data.recent(self.conn, UID, None, 5)],
                         [ids['next'], ids['legs'], ids['pushups'], ids['old']])
        (planned,) = wilo_data.recent(self.conn, UID, 'planned', 5)
        crane = planned['exercises'][2]
        self.assertEqual({k: v for k, v in crane.items() if k != 'sets'},
                         {'id': self.ex(UID, 'next', 'x3'), 'name': 'crane-plane', 'tag_keys': ['Side']})
        self.assertEqual([{k: v for k, v in s.items() if k != 'id'} for s in crane['sets']],
                         [{'planned_lbs': 0, 'planned_reps': 6, 'planned_tags': {'Side': 'R'}},
                          {'planned_lbs': 0, 'planned_reps': 6, 'planned_tags': {'Side': 'L'}}])  # 0 lbs stays
        (row,) = wilo_data.recent(self.conn, UID, 'done', 1)
        self.assertEqual((row['id'], row['date'], row['finished_at']), (ids['legs'], '2026-11-04', '2026-11-04T23:00:00.000Z'))
        calf = row['exercises'][0]  # the user's own, added first
        self.assertEqual((calf['name'], calf['origin']), ('Calf raises ', 'user'))
        self.assertEqual([{k: v for k, v in s.items() if k != 'id'} for s in calf['sets']], [
            {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 50, 'reps': 10}])
        self.assertNotIn('planned_reps', row['exercises'][2]['sets'][0])  # a done workout in a list: no plan
        self.assertEqual(wilo_data.get(self.conn, UID, ids['legs'])['exercises'][2]['sets'][0]['planned_reps'], 10)
        self.assertEqual(wilo_data.get(self.conn, OTHER, ids['legs']), {'ok': False, 'errors': [f'no workout {ids["legs"]}']})
        # Taken out by the user after logging a set: there with its status, in a list too.
        crane = self.ex(OTHER, 'legs', 'x3')
        theirs = self.wid(OTHER, 'legs')
        self.assertEqual([x.get('status') for x in wilo_data.get(self.conn, OTHER, theirs)['exercises'] if x['id'] == crane],
                         ['removed'])
        (listed,) = [w for w in wilo_data.recent(self.conn, OTHER, None, 5) if w['id'] == theirs]
        self.assertIn(crane, [x['id'] for x in listed['exercises']])

    def test_tracker_doc_keeps_a_custom_value_and_leaves_out_an_exercise_removed_before_logging(self):
        first = [{'exId': 'x1', 'name': 'Seated calf raises', 'sets': [{'lbs': 50, 'reps': 10}]},
                 {'exId': 'x2', 'name': 'Nordic curl', 'sets': [{'reps': 5}, {'reps': 5}]}]
        self.seed({(UID, 'calves'): {
            'name': 'calves', 'status': 'done', 'assignedFor': '2026-12-01', 'finishedAt': '2026-12-01T23:00:00Z',
            'plan': first, 'diffs': [], 'exercises': first[:1],
            'log': [{'exId': 'x1', 'name': 'Seated calf raises', 'sets': [{'lbs': 50, 'reps': 10, 'custom': '30',
                                                                          'done': True}]}]}})
        (doc,) = wilo_data.tracker_workouts(self.conn, UID)
        self.assertEqual([x['exId'] for x in doc['log']], ['x1'])  # x2 was taken out with nothing logged
        self.assertEqual(doc['log'][0]['sets'][0]['custom'], '30')  # typed with no custom column, still kept

    def test_history_names_and_isolation(self):
        (h,) = wilo_data.history(self.conn, UID, 'push up', 5)
        self.assertEqual(h, {'workout_id': self.wid(UID, 'pushups'), 'workout': 'w', 'status': 'done',
                             'finished_at': '2026-10-02T22:36:00.000Z', 'exercise_id': self.ex(UID, 'pushups', 'u-1'),
                             'name': 'Pushups ', 'origin': 'user', 'sets': [{'id': h['sets'][0]['id'], 'reps': 10, 'done': True}]})
        self.assertEqual(wilo_data.history(self.conn, OTHER, 'push up', 5)[0]['sets'][0]['reps'], 99)
        self.assertEqual([x['date'] for x in wilo_data.history(self.conn, UID, 'leg press', 5)], ['2026-11-04', '2026-10-01'])
        n = {x['name']: x for x in wilo_data.names(self.conn, UID)}
        self.assertEqual(n['Leg press']['count'], 2)
        self.assertEqual(n['Leg press']['lastDone'], '2026-11-04T23:00:00.000Z')

    def test_history_leaves_out_removed_exercises_and_recent_filters_by_status(self):
        self.assertEqual([w['id'] for w in wilo_data.recent(self.conn, UID, 'planned', 5)], [self.wid(UID, 'next')])
        self.assertEqual(len(wilo_data.recent(self.conn, UID, 'done', 2)), 2)
        self.assertEqual(len(wilo_data.history(self.conn, UID, 'leg press', 1)), 1)
        gone = done('Push-ups', [{'reps': 12, 'done': True}], '2026-10-08T17:00:00Z')
        gone['log'][0]['removed'] = True
        self.seed({(UID, 'pushups'): done('Pushups ', [{'reps': 10, 'done': True}], '2026-10-02T22:36:00Z'),
                   (UID, 'gone'): gone})
        self.assertEqual([x['workout_id'] for x in wilo_data.history(self.conn, UID, 'push up', 5)],
                         [self.wid(UID, 'pushups')])

    def test_records_from_history_agrees_with_the_view(self):
        mine = wilo_data.records_from_history(self.conn, UID)
        view = {}
        for key, lbs, reps in self.conn.execute('SELECT record_key, lbs, reps FROM training.records WHERE uid = %s', [UID]):
            view.setdefault(key, set()).add((float(lbs), float(reps)))
        self.assertEqual({k: {(float(p['lbs']), float(p['reps'])) for p in v} for k, v in mine.items()}, view)


class ListTest(PgTestCase):
    def planned(self, day):
        plan = [{'exId': 'x1', 'name': 'squat', 'sets': [{'reps': 5, 'done': False}]}]
        return {'name': day, 'status': 'planned', 'assignedFor': day, 'diffs': [], 'log': [], 'plan': plan, 'exercises': plan}

    def test_planned_comes_earliest_day_first_so_today_is_first(self):
        # #138: newest first plus a small limit hid today behind a week of later plans
        self.seed({(UID, k): self.planned(d) for k, d in (('sun', '2026-11-09'), ('today', '2026-11-05'), ('sat', '2026-11-08'))})
        self.assertEqual([w['name'] for w in wilo_data.recent(self.conn, UID, 'planned', 2)], ['2026-11-05', '2026-11-08'])

    def test_lists_are_capped(self):
        self.seed({(UID, f'd{i}'): done('x', [{'reps': 1, 'done': True}], f'2026-10-1{i}T00:00:00Z') for i in range(10)})
        self.assertEqual(len(wilo_data.recent(self.conn, UID, None, 12)), wilo_data.MAX_LIST)


class FlashbackTest(PgTestCase):
    """The Finish card's flashback: only where today beats the latest workout 2+ weeks old."""

    def setUp(self):
        super().setUp()
        self.docs = {(UID, f'{day}-{name}'): done(name, [{'lbs': lbs, 'reps': reps, 'done': True}], day + 'T12:00:00Z')
                     for day, name, lbs, reps in [('2026-09-01', 'Lat pulldown', 40, 12), ('2026-09-10', 'Lat pulldown', 45, 12),
                                                  ('2026-09-10', 'Leg press', 140, 10), ('2026-10-01', 'Lat pulldown', 50, 12),
                                                  ('2026-09-25', 'Lat pulldown', 30, 12)]}
        self.seed(self.docs)

    def fb(self, log, today='2026-10-10'):
        return wilo_data.flashback(self.conn, UID, log, 'today', date.fromisoformat(today))

    def test_compares_with_the_latest_workout_at_least_two_weeks_old(self):
        log = [{'name': 'lat pulldown ', 'sets': [{'lbs': 55, 'reps': 12, 'done': True}, {'lbs': 60, 'reps': 3}]}]
        (f,) = self.fb(log)   # Sep 25, not Oct 1 (under two weeks) or Sep 10 (older); the undone 60 doesn't count
        self.assertEqual((f['then'], f['now']), ({'day': '2026-09-25', 'lbs': 30, 'reps': 12}, {'lbs': 55, 'reps': 12}))

    def test_nothing_when_nothing_went_up(self):
        self.assertEqual(self.fb([{'name': 'Leg press', 'sets': [{'lbs': 100, 'reps': 10, 'done': True}]}]), [])
        self.assertEqual(self.fb([{'name': 'Squat', 'sets': [{'lbs': 100, 'reps': 10, 'done': True}]}]), [])  # new

    def test_compares_with_the_strongest_set_then_not_a_warm_up(self):
        self.seed({**self.docs, (UID, '2026-09-25-Lat pulldown'): done(
            'Lat pulldown', [{'lbs': 10, 'reps': 12, 'done': True}, {'lbs': 30, 'reps': 12, 'done': True}], '2026-09-25T12:00:00Z')})
        (f,) = self.fb([{'name': 'Lat pulldown', 'sets': [{'lbs': 50, 'reps': 12, 'done': True}]}])
        self.assertEqual(f['then']['lbs'], 30)   # the 30, not the 10 warm-up

    def test_heavier_for_fewer_reps_does_not_count_but_a_lighter_set_that_beats_it_does(self):
        log = [{'name': 'Leg press', 'sets': [{'lbs': 160, 'reps': 8, 'done': True}]}]
        self.assertEqual(self.fb(log), [])   # 140 x 10 -> 160 x 8: arguable, so nothing
        log[0]['sets'].append({'lbs': 145, 'reps': 10, 'done': True})
        (f,) = self.fb(log)
        self.assertEqual((f['then']['lbs'], f['now']), (140, {'lbs': 145, 'reps': 10}))

    def test_more_reps_at_the_same_weight_counts_and_biggest_gain_first(self):
        log = [{'name': 'Leg press', 'sets': [{'lbs': 140, 'reps': 12, 'done': True}]},
               {'name': 'Lat pulldown', 'sets': [{'lbs': 55, 'reps': 12, 'done': True}]}]
        self.assertEqual([f['name'] for f in self.fb(log)], ['Lat pulldown', 'Leg press'])


class ProfileTest(PgTestCase):
    def edit(self, uid=UID, write=True, **sections):
        return wilo_data.update_profile(self.conn, uid, sections, write, NOW)

    def test_round_trip_per_user(self):
        empty = {'exists': False, 'profile': dict.fromkeys(wilo_data.PROFILE_SECTIONS, ''), 'updatedAt': None}
        self.assertEqual(wilo_data.profile(self.conn, UID), empty)
        self.assertEqual(self.edit(write=False, preferences='- no cues')['changes'], ['preferences: "" -> "- no cues"'])
        self.assertEqual(self.count('app.coach_profiles'), 0)
        self.edit(preferences='- no cues', plan='PPL')
        self.assertEqual(self.edit(plan='', notes='loved it')['changes'], ['notes: "" -> "loved it"', 'plan: "PPL" -> ""'])
        self.assertEqual(wilo_data.profile(self.conn, UID), {'exists': True, 'updatedAt': '2026-10-06T11:11:56.820Z', 'profile': {
            'preferences': '- no cues', 'limitations': '', 'plan': '', 'notes': 'loved it'}})
        self.assertIsNone(self.conn.execute('SELECT plan FROM app.coach_profiles').fetchone()[0])
        self.assertEqual(wilo_data.profile(self.conn, OTHER), empty)
        self.assertFalse(wilo_data.update_profile(self.conn, UID, {'mood': 'x'}, True, NOW)['ok'])


class McpTest(PgTestCase):
    """The tools through the MCP layer: their parameter schemas check the shapes before anything runs."""

    def setUp(self):
        super().setUp()
        self.seed({(UID, 'a'): done('Bench press', [{'lbs': 135, 'reps': 10, 'done': True}], '2026-10-01T00:00:00Z'),
                   (OTHER, 'b'): done('Bench press', [{'lbs': 225, 'reps': 5, 'done': True}], '2026-10-02T00:00:00Z')})
        self.uid = UID
        self.saved = srv.store, srv.db, srv.current_uid
        srv.store, srv.current_uid = (lambda: self.conn), (lambda: self.uid)
        srv.db = lambda: self.fail('workout and profile tools must not touch Firestore')

    def tearDown(self):
        srv.store, srv.db, srv.current_uid = self.saved

    def call(self, tool, **args):
        res = asyncio.run(srv.server.call_tool(tool, args))
        self.assertFalse(res.is_error, res.content)
        return getattr(res, 'structured_content', None) or json.loads(res.content[0].text)

    def test_tools(self):
        self.assertEqual([h['sets'][0]['lbs'] for h in self.call('exercise_history', name='bench')['history']], [135])
        (a,) = self.call('recent_workouts', status='done')['workouts']
        self.assertFalse(self.call('get_workout', workout_id=self.wid(OTHER, 'b'))['ok'])
        self.assertEqual(self.call('get_workout', workout_id=a['id'])['name'], 'w')
        out = self.call('assign_workout', **{**MINIMAL, 'date': '2026-10-05'}, write=True)
        squats = out['exercises'][0]['id']
        ops = [{'op': 'set', 'exercise_id': squats, 'name': 'front squat'}]
        self.assertTrue(self.call('change_workout', workout_id=out['id'], ops=ops, write=True)['ok'])
        saved, srv._today = srv._today, (lambda: '2026-10-05')
        try:
            self.assertEqual(self.call('current_workout')['workout'].splitlines()[1], f'{squats} front squat: plan 8')
            self.assertIn('Bench press 10@135', self.call('training_summary')['summary'])
        finally:
            srv._today = saved
        self.assertTrue(self.call('change_workout', workout_id=out['id'], date='2026-10-07', write=True)['ok'])
        self.assertEqual(self.call('get_workout', workout_id=out['id'])['date'], '2026-10-07')
        self.assertTrue(self.call('delete_workout', workout_id=out['id'], write=True)['ok'])
        self.call('update_profile', preferences='- no cues', write=True)
        self.assertEqual(self.call('get_profile')['profile']['preferences'], '- no cues')
        self.uid = OTHER
        self.assertFalse(self.call('get_profile')['exists'])
        self.assertEqual([n['name'] for n in self.call('exercise_names')['names']], ['Bench press'])

    def test_the_parameter_schemas_refuse_bad_shapes(self):
        bad = {'negative reps': ('assign_workout', {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'reps': -5}]}]}),
               'no exercise name': ('assign_workout', {**MINIMAL, 'exercises': [{'sets': []}]}),
               'text weight': ('assign_workout', {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'lbs': 'heavy'}]}]}),
               'not a date': ('assign_workout', {**MINIMAL, 'date': 'tomorrow'}),
               'unknown op': ('change_workout', {'workout_id': 1, 'ops': [{'op': 'explode'}]}),
               'remove without an id': ('change_workout', {'workout_id': 1, 'ops': [{'op': 'remove'}]}),
               'negative position': ('change_workout', {'workout_id': 1, 'ops': [{'op': 'move', 'exercise_id': 1, 'position': -1}]}),
               'the old exId': ('change_workout', {'workout_id': 1, 'ops': [{'op': 'remove', 'exId': 'x1'}]})}
        for label, (tool, args) in bad.items():
            with self.subTest(label), self.assertRaises(ToolError):
                asyncio.run(srv.server.call_tool(tool, args))
        self.assertEqual(self.count('training.edits WHERE reason IS NOT NULL'), 0)

    def test_workout_schema_points_at_the_tools_shapes(self):
        shapes = self.call('workout_schema')
        self.assertEqual(sorted(shapes['exercise']['properties']), ['cue', 'name', 'rest_seconds', 'sets', 'tag_keys', 'timed'])
        self.assertEqual(sorted(shapes['op']['discriminator']['mapping']), ['add', 'move', 'remove', 'set'])
