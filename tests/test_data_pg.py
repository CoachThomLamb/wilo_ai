"""wilo/data.py's workouts and profile on Postgres (#241). Workouts are seeded as rows through the loader
(wilo/training_load.py) from made-up docs in the tracker's shape. On a throwaway Postgres (see tests/pg_testdb.py)."""

import asyncio
import json
from datetime import date

from pg_testdb import DatabaseTestCase
from test_wilo_data import LEGS, MINIMAL, NOW, OTHER, UID, done, real_shape
from wilo import data as wilo_data
from wilo import mcp_server as srv
from wilo import training


class PgTestCase(DatabaseTestCase):
    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]


class AssignTest(PgTestCase):
    def test_dry_run_writes_nothing_then_write_makes_the_plan(self):
        out = wilo_data.assign(self.conn, UID, MINIMAL, write=False, now=NOW)
        self.assertTrue(out['ok'] and out['dryRun'])
        self.assertEqual(out['exercises'], [{'exId': 'x1', 'name': 'squats', 'sets': 1}])
        self.assertEqual(self.count('training.workouts'), 0)
        out = wilo_data.assign(self.conn, UID, {**MINIMAL, 'exercises': [
            {'name': 'squats', 'cue': 'deep', 'sets': [{'reps': 8, 'lbs': 135, 'done': True}, {'reps': '', 'done': False}]},
            {'name': 'plank', 'timed': True, 'custom_name': 'Side', 'sets': [{'reps': 30, 'custom': 'L', 'done': False}]}]},
            write=True, now=NOW)
        doc = wilo_data.get(self.conn, UID, out['docId'])
        self.assertEqual((doc['status'], doc['assignedFor'], doc['log'], doc['nextExId']), ('planned', '2026-10-06', [], 3))
        self.assertEqual(doc['exercises'], [
            {'exId': 'x1', 'name': 'squats', 'cue': 'deep',
             'sets': [{'lbs': 135, 'reps': 8, 'done': False}, {'lbs': '', 'reps': '', 'done': False}]},  # never done
            {'exId': 'x2', 'name': 'plank', 'timed': True, 'custom_name': 'Side',
             'sets': [{'lbs': '', 'reps': 30, 'done': False, 'custom': 'L'}]}])
        who = self.conn.execute('SELECT DISTINCT by, source, reason FROM training.edits').fetchall()
        self.assertEqual(who, [('wilo', 'chat', 'assign_workout')])

    def test_rest_seconds_is_planned_changed_and_cleared(self):
        out = wilo_data.assign(self.conn, UID, {**MINIMAL, 'exercises': [
            {'name': 'squats', 'rest_seconds': 120, 'sets': [{'reps': 5, 'done': False}]},
            {'name': 'curls', 'sets': [{'reps': 10, 'done': False}]}]}, write=True, now=NOW)
        doc_id = out['docId']
        ex = wilo_data.get(self.conn, UID, doc_id)['exercises']
        self.assertEqual((ex[0]['rest_seconds'], 'rest_seconds' in ex[1]), (120, False))
        self.assertFalse(wilo_data.assign(self.conn, UID, {**MINIMAL, 'exercises': [
            {'name': 'x', 'rest_seconds': -5, 'sets': []}]}, write=False, now=NOW)['ok'])  # no negative rest
        for value, want in ((90, 90), (None, None)):
            self.assertTrue(wilo_data.change(self.conn, UID, doc_id, [
                {'op': 'set', 'exId': 'x1', 'fields': {'rest_seconds': value}}], True, NOW)['ok'])
            ex = wilo_data.get(self.conn, UID, doc_id)['exercises'][0]
            self.assertEqual(ex.get('rest_seconds'), want)

    def test_invalid_workout_bad_date_and_taken_id_are_refused(self):
        self.assertFalse(wilo_data.assign(self.conn, UID, {'name': 'x', 'exercises': [{'sets': []}]}, True, NOW)['ok'])
        out = wilo_data.assign(self.conn, UID, {**MINIMAL, 'assignedFor': 'tomorrow'}, True, NOW)
        self.assertIn('not a YYYY-MM-DD date', out['errors'][0])
        self.assertEqual(self.count('training.workouts'), 0)
        self.assertTrue(wilo_data.assign(self.conn, UID, MINIMAL, True, NOW)['ok'])
        self.assertIn('already exists', wilo_data.assign(self.conn, UID, MINIMAL, True, NOW)['errors'][0])

    def test_same_name_same_minute_for_another_day_gets_its_own_id(self):
        a = wilo_data.assign(self.conn, UID, {**MINIMAL, 'assignedFor': '2026-10-08'}, write=True, now=NOW)
        b = wilo_data.assign(self.conn, UID, {**MINIMAL, 'assignedFor': '2026-10-10'}, write=True, now=NOW)
        self.assertTrue(a['ok'] and b['ok'])  # three days planned at once (#287)
        self.assertEqual(b['docId'], a['docId'] + '-2')
        self.assertEqual(self.count('training.workouts'), 2)

    def test_loose_sets_are_accepted(self):
        w = {'name': 'core', 'exercises': [{'name': 'plank', 'timed': True, 'sets': [{'seconds': 30}, {'reps': 30}]}]}
        out = wilo_data.assign(self.conn, UID, w, write=True, now=NOW)  # done left out, seconds for a timed set (#287)
        self.assertTrue(out['ok'], out)
        self.assertEqual(wilo_data.get(self.conn, UID, out['docId'])['exercises'][0]['sets'],
                         [{'lbs': '', 'reps': 30, 'done': False}] * 2)

    def test_writes_only_under_own_uid(self):
        wilo_data.assign(self.conn, OTHER, MINIMAL, write=True, now=NOW)
        self.assertEqual(self.conn.execute('SELECT uid FROM training.workouts').fetchall(), [(OTHER,)])


class ChangeTest(PgTestCase):
    def setUp(self):
        super().setUp()
        self.doc_id = wilo_data.assign(self.conn, UID, LEGS, write=True, now=NOW)['docId']

    def change(self, ops, write=True, uid=UID):
        return wilo_data.change(self.conn, uid, self.doc_id, ops, write, NOW)

    def doc(self):
        return wilo_data.get(self.conn, UID, self.doc_id)

    def log_a_set(self):
        """The tracker ticks squat's first set (as the user) and the workout is in progress."""
        user = training.Who('user', 'tracker')
        wid, sid = self.conn.execute(
            "SELECT w.id, s.id FROM training.sets s JOIN training.workout_exercises we ON we.id = s.workout_exercise_id "
            "JOIN training.workouts w ON w.id = we.workout_id WHERE we.ex_key = 'x1' AND s.position = 0").fetchone()
        training.write(self.conn, user, 'set', sid, reps=5, lbs=135, done=True)
        training.write(self.conn, user, 'workout', wid, status='in progress')

    def test_each_op(self):
        self.change([{'op': 'replace', 'exId': 'x1', 'exercise': {'name': 'leg press', 'sets': [{'lbs': 200, 'reps': 10, 'done': False}]}}])
        self.change([{'op': 'move', 'exId': 'x3', 'to': 0}, {'op': 'remove', 'exId': 'x2'}])
        self.assertEqual([x['name'] for x in self.doc()['exercises']], ['calf raise', 'leg press'])
        self.change([{'op': 'add', 'exercise': {'name': 'lunges', 'sets': [{'reps': 10, 'done': False}]}, 'at': 1},
                     {'op': 'set', 'exId': 'x3', 'fields': {'cue': 'slow', 'sets': [{'reps': 20, 'done': True}]}},
                     {'op': 'workout', 'name': 'legs (knee)', 'assignedFor': '2026-10-09'}])
        doc = self.doc()
        self.assertEqual([(x['exId'], x['name']) for x in doc['exercises']],
                         [('x3', 'calf raise'), ('x5', 'lunges'), ('x4', 'leg press')])  # new ones get new ids
        self.assertEqual(doc['exercises'][0]['cue'], 'slow')
        self.assertEqual(doc['exercises'][0]['sets'], [{'lbs': '', 'reps': 20, 'done': False}])  # one set now, not done
        self.assertEqual((doc['name'], doc['assignedFor'], doc['nextExId']), ('legs (knee)', '2026-10-09', 6))
        self.assertEqual(wilo_data.view({'docId': self.doc_id, **doc})['changes'], 3)
        status = dict(self.conn.execute('SELECT ex_key, status FROM training.workout_exercises').fetchall())
        self.assertEqual(status, {'x1': 'replaced', 'x2': 'removed', 'x3': 'active', 'x4': 'active', 'x5': 'active'})
        self.assertEqual(self.conn.execute("SELECT r.ex_key FROM training.workout_exercises x JOIN "
                                           "training.workout_exercises r ON r.id = x.replaced_by").fetchall(), [('x4',)])

    def test_dry_run_and_refusals_write_nothing(self):
        before = (self.doc(), self.count('training.edits'))
        out = self.change([{'op': 'remove', 'exId': 'x1'}], write=False)
        self.assertEqual((out['dryRun'], [x['name'] for x in out['exercises']]), (True, ['leg curl', 'calf raise']))
        for ops in ([{'op': 'remove', 'exId': 'x9'}], [{'op': 'explode'}], [],
                    [{'op': 'set', 'exId': 'x1', 'fields': {'sets': [{'reps': -1, 'done': False}]}}],
                    [{'op': 'workout', 'assignedFor': 'someday'}]):
            with self.subTest(ops=ops):
                self.assertFalse(self.change(ops)['ok'])
        self.assertFalse(self.change([{'op': 'remove', 'exId': 'x1'}], uid=OTHER)['ok'])  # not theirs
        self.assertFalse(wilo_data.change(self.conn, UID, 'nope', [{'op': 'remove', 'exId': 'x1'}], True, NOW)['ok'])
        self.assertEqual((self.doc(), self.count('training.edits')), before)

    def test_loose_op_shapes_are_accepted(self):
        out = self.change([{'workout': {'assignedFor': '2026-10-09'}},  # the shape Claude tries first (#287)
                           {'op': 'add', 'exercise': {'name': 'plank', 'timed': True, 'sets': [{'seconds': 30}]}}])
        self.assertTrue(out['ok'], out)
        doc = self.doc()
        self.assertEqual(doc['assignedFor'], '2026-10-09')
        self.assertEqual(doc['exercises'][-1]['sets'], [{'lbs': '', 'reps': 30, 'done': False}])

    def test_never_touches_the_log_and_refuses_a_done_workout(self):
        self.log_a_set()
        self.change([{'op': 'set', 'exId': 'x1', 'fields': {'sets': [{'lbs': 155, 'reps': 3, 'done': False}]}}])
        doc = self.doc()
        self.assertEqual(doc['status'], 'in progress')
        self.assertEqual(doc['exercises'][0]['sets'], [{'lbs': 155, 'reps': 3, 'done': False}])
        self.assertEqual(doc['log'][0]['sets'][0], {'lbs': 135, 'reps': 5, 'done': True})  # what was done stays
        self.assertEqual(self.count('training.sets WHERE NOT planned'), 2)  # sets no longer planned keep their row
        self.assertEqual(len(doc['log'][0]['sets']), 1)  # but drop out of the log while nothing is logged on them
        self.conn.execute("UPDATE training.workouts SET status = 'done'")
        self.assertIn('is done', self.change([{'op': 'remove', 'exId': 'x1'}])['errors'][0])

    def test_reopen_then_change(self):
        self.log_a_set()
        self.assertIn('not done', wilo_data.reopen(self.conn, UID, self.doc_id, True, NOW)['errors'][0])
        self.conn.execute("UPDATE training.workouts SET status = 'done', finished_at = now(), rating = 'good'")
        self.assertTrue(wilo_data.reopen(self.conn, UID, self.doc_id, False, NOW)['dryRun'])
        self.assertEqual(self.doc()['status'], 'done')
        self.assertFalse(wilo_data.reopen(self.conn, OTHER, self.doc_id, True, NOW)['ok'])
        self.assertTrue(wilo_data.reopen(self.conn, UID, self.doc_id, True, NOW)['ok'])
        doc = self.doc()
        self.assertEqual((doc['status'], doc['rating'], doc['log'][0]['sets'][0]['done']), ('in progress', 'good', True))
        self.assertTrue(self.change([{'op': 'remove', 'exId': 'x1'}])['ok'])

    def test_delete_a_plan_but_not_logged_training(self):
        self.assertTrue(wilo_data.delete_workout(self.conn, UID, self.doc_id, False)['dryRun'])
        self.assertFalse(wilo_data.delete_workout(self.conn, OTHER, self.doc_id, True)['ok'])
        self.assertEqual(self.count('training.workouts'), 1)
        out = wilo_data.delete_workout(self.conn, UID, self.doc_id, True)
        self.assertEqual(len(out['deleted']['exercises']), 3)
        self.assertEqual([self.count(f'training.{t}') for t in ('workouts', 'workout_exercises', 'sets', 'edits')], [0] * 4)
        self.doc_id = wilo_data.assign(self.conn, UID, LEGS, write=True, now=NOW)['docId']
        self.log_a_set()
        self.assertIn('logged sets', wilo_data.delete_workout(self.conn, UID, self.doc_id, True)['errors'][0])


class ReadTest(PgTestCase):
    """The coach's reads, on the same docs as test_wilo_data.py's ShortAnswersTest and HistoryNamesTest."""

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

    def test_summary_and_current_match_firestore(self):
        out = wilo_data.summary(self.conn, UID, '2026-11-05', 14).splitlines()
        self.assertEqual(out, ['2026-11-04 legs: Calf raises 2×10@60 | Leg press 10@90 10@180 10@270 (note: knee ok)'
                               ' | crane-plane 6 R | not done: Treadmill', 'planned: 2026-11-06 chest (3 exercises)'])
        self.assertEqual(wilo_data.current(self.conn, UID, '2026-11-06').splitlines(), [
            'chest (docId next, 2026-11-06, planned)', 'x1 Treadmill: plan 300s', 'x2 Leg press: plan 10@90 3×10@200',
            'x3 crane-plane: plan 6 R 6 L'])
        self.assertEqual(wilo_data.current(self.conn, UID, '2026-11-05'),
                         'nothing in progress or planned for 2026-11-05; next planned: 2026-11-06 chest (docId next)')

    def test_current_in_progress_matches_the_log_by_exid(self):
        # One difference from Firestore: an exercise the user removed is out of the plan (status removed), so it
        # isn't listed as "removed by the user".
        self.assertEqual(wilo_data.current(self.conn, OTHER, '2026-11-06').splitlines(), [
            'their legs (docId legs, 2026-11-06, in progress)',
            'x1 Treadmill: plan 300s | done none',
            'x2 Leg press: plan 10@90 3×10@200 | done 10@90 10@180 10@270 (note: knee ok)',
            'u-a1 Calf raises (added by the user): done 2×10@60'])

    def test_recent_views(self):
        self.assertEqual([w['docId'] for w in wilo_data.recent(self.conn, UID, None, 5)], ['next', 'legs', 'pushups', 'old'])
        (planned,) = wilo_data.recent(self.conn, UID, 'planned', 5)
        self.assertEqual(planned['exercises'][2], {'exId': 'x3', 'name': 'crane-plane', 'custom_name': 'Side',
                                                   'sets': [{'lbs': 0, 'reps': 6, 'custom': 'R'}, {'lbs': 0, 'reps': 6, 'custom': 'L'}]})
        (row,) = wilo_data.recent(self.conn, UID, 'done', 1)
        self.assertNotIn('exercises', row)
        self.assertEqual(row['log'][0], {'exId': 'u-a1', 'name': 'Calf raises ', 'sets': [
            {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 50, 'reps': 10}]})

    def test_log_keeps_a_custom_value_and_leaves_out_an_exercise_removed_before_logging(self):
        first = [{'exId': 'x1', 'name': 'Seated calf raises', 'sets': [{'lbs': 50, 'reps': 10}]},
                 {'exId': 'x2', 'name': 'Nordic curl', 'sets': [{'reps': 5}, {'reps': 5}]}]
        self.seed({(UID, 'calves'): {
            'name': 'calves', 'status': 'done', 'assignedFor': '2026-12-01', 'finishedAt': '2026-12-01T23:00:00Z',
            'plan': first, 'diffs': [], 'exercises': first[:1],
            'log': [{'exId': 'x1', 'name': 'Seated calf raises', 'sets': [{'lbs': 50, 'reps': 10, 'custom': '30',
                                                                          'done': True}]}]}})
        log = wilo_data.get(self.conn, UID, 'calves')['log']
        self.assertEqual([x['exId'] for x in log], ['x1'])  # x2 was taken out with nothing logged
        self.assertEqual(log[0]['sets'][0]['custom'], '30')  # typed with no custom column, still kept

    def test_history_names_and_isolation(self):
        h = wilo_data.history(self.conn, UID, 'push up', 5)
        self.assertEqual([(x['docId'], x['sets']) for x in h], [('pushups', [{'lbs': '', 'reps': 10, 'done': True}])])
        self.assertEqual(wilo_data.history(self.conn, OTHER, 'push up', 5)[0]['sets'][0]['reps'], 99)
        n = {x['name']: x for x in wilo_data.names(self.conn, UID)}
        self.assertEqual(n['Leg press']['count'], 2)
        self.assertEqual(n['Leg press']['lastDone'], '2026-11-04T23:00:00.000Z')
        self.assertEqual(wilo_data.get(self.conn, UID, 'legs')['name'], 'legs')  # same doc id, each their own
        self.assertEqual(wilo_data.get(self.conn, OTHER, 'legs')['name'], 'their legs')
        self.assertIs(wilo_data.get(self.conn, OTHER, 'next')['ok'], False)

    def test_history_leaves_out_removed_exercises_and_recent_filters_by_status(self):
        self.assertEqual([w['docId'] for w in wilo_data.recent(self.conn, UID, 'planned', 5)], ['next'])
        self.assertEqual(len(wilo_data.recent(self.conn, UID, 'done', 2)), 2)
        self.assertEqual(len(wilo_data.history(self.conn, UID, 'leg press', 1)), 1)
        gone = done('Push-ups', [{'reps': 12, 'done': True}], '2026-10-08T17:00:00Z')
        gone['log'][0]['removed'] = True
        self.seed({(UID, 'pushups'): done('Pushups ', [{'reps': 10, 'done': True}], '2026-10-02T22:36:00Z'),
                   (UID, 'gone'): gone})
        self.assertEqual([x['docId'] for x in wilo_data.history(self.conn, UID, 'push up', 5)], ['pushups'])

    def test_records_from_history_agrees_with_the_view(self):
        mine = wilo_data.records_from_history(self.conn, UID)
        view = {}
        for key, lbs, reps in self.conn.execute('SELECT record_key, lbs, reps FROM training.records WHERE uid = %s', [UID]):
            view.setdefault(key, set()).add((float(lbs), float(reps)))
        self.assertEqual({k: {(float(p['lbs']), float(p['reps'])) for p in v} for k, v in mine.items()}, view)


class ListTest(PgTestCase):
    def planned(self, day):
        return {'name': day, 'status': 'planned', 'assignedFor': day, 'diffs': [], 'log': [],
                'plan': [{'exId': 'x1', 'name': 'squat', 'sets': [{'reps': 5, 'done': False}]}]}

    def test_planned_comes_earliest_day_first_so_today_is_first(self):
        # #138: newest first plus a small limit hid today behind a week of later plans
        self.seed({(UID, k): {**self.planned(d), 'exercises': self.planned(d)['plan']}
                   for k, d in (('sun', '2026-11-09'), ('today', '2026-11-05'), ('sat', '2026-11-08'))})
        self.assertEqual([w['docId'] for w in wilo_data.recent(self.conn, UID, 'planned', 2)], ['today', 'sat'])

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
    """The tools through the MCP layer, with WILO_DATABASE_URL set (store() is Postgres)."""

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

    def test_tools_on_postgres(self):
        self.assertEqual([h['sets'][0]['lbs'] for h in self.call('exercise_history', name='bench')['history']], [135])
        self.assertEqual([w['docId'] for w in self.call('recent_workouts', status='done')['workouts']], ['a'])
        self.assertFalse(self.call('get_workout', doc_id='b')['ok'])
        doc_id = self.call('assign_workout', workout={**MINIMAL, 'assignedFor': '2026-10-05'}, write=True)['docId']
        ops = [{'op': 'set', 'exId': 'x1', 'fields': {'name': 'front squat'}}]
        self.assertTrue(self.call('change_workout', doc_id=doc_id, ops=ops, write=True)['ok'])
        saved, srv._today = srv._today, (lambda: '2026-10-05')
        try:
            self.assertEqual(self.call('current_workout')['workout'].splitlines()[1], 'x1 front squat: plan 8')
            self.assertIn('Bench press 10@135', self.call('training_summary')['summary'])
        finally:
            srv._today = saved
        self.assertTrue(self.call('delete_workout', doc_id=doc_id, write=True)['ok'])
        self.call('update_profile', preferences='- no cues', write=True)
        self.assertEqual(self.call('get_profile')['profile']['preferences'], '- no cues')
        self.uid = OTHER
        self.assertFalse(self.call('get_profile')['exists'])
        self.assertEqual([n['name'] for n in self.call('exercise_names')['names']], ['Bench press'])
