"""Tests for the training tables (#241): the loader's mapping (no database needed) and, on a throwaway Postgres
(WILO_TEST_DATABASE_URL, see tests/pg_fake.py), the loader's count check and wilo/training.py's write().
Every doc here is made up."""

import os
import unittest
from collections import Counter
from unittest import mock

from wilo import training_load
from wilo.training_load import counts_in, hevy_tags, rows_from_doc

URL = os.environ.get('WILO_TEST_DATABASE_URL')


def ex(ex_id, name, sets, **kw):
    return {'exId': ex_id, 'name': name, 'sets': sets, **kw}


def s(reps, lbs='', done=False, custom=None):
    return {'reps': reps, 'lbs': lbs, 'done': done, 'custom': custom}


def wilo_doc():
    """Planned A, B, C. The coach adds D, removes B, replaces C with E, moves D first, changes A's sets, renames
    the workout. The user logs A (one planned set skipped, one extra), adds F, deletes G after adding it."""
    plan = [ex('x1', 'Squat', [s(5, 100), s(5, 100), s(5, 100)]),
            ex('x2', 'Row', [s(10, 50)], custom_name='Grip', cue='slow'),
            ex('x3', 'Plank', [s(30)], timed=True)]
    diffs = [{'at': '2026-11-01T10:00:00.000Z', 'ops': [
        {'op': 'add', 'exercise': ex('x4', 'Curl', [s(12, 20)])},
        {'op': 'remove', 'exId': 'x2'},
        {'op': 'replace', 'exId': 'x3', 'exercise': ex('x5', 'Side plank', [s(20), s(20)], timed=True)}]},
        {'at': '2026-11-01T11:00:00.000Z', 'ops': [
            {'op': 'move', 'exId': 'x4', 'to': 0},
            {'op': 'set', 'exId': 'x1', 'fields': {'sets': [s(3, 120), s(3, 120)]}},
            {'op': 'workout', 'name': 'Legs+'}]}]
    exercises = [ex('x4', 'Curl', [s(12, 20)]), ex('x1', 'Squat', [s(3, 120), s(3, 120)]),
                 ex('x5', 'Side plank', [s(20), s(20)], timed=True)]
    log = [ex('u-1', 'Calf raise ', [s(15, 0, True), s(15, '', True)], custom_name='Side',
              media=[{'type': 'video'}]),
           ex('u-2', 'Oops', [s(1)], removed=True),
           ex('x1', 'Squat', [s(3, 120, True), s(3, 120, False), s(2, 120, True, 'L')], note='felt good',
              custom_name='Side'),
           ex('x4', 'Curl', [s(12, 20, True)]),
           ex('x5', 'Side plank', [s(25, '', True)], timed=False)]
    return {'id': 'w1', 'name': 'Legs+', 'status': 'done', 'assignedFor': '2026-11-01', 'createdAt': '2026-10-31T09:00:00.000Z',
            'finishedAt': '2026-11-01T12:00:00.000Z', 'rating': 4, 'plan': plan, 'diffs': diffs, 'exercises': exercises,
            'nextExId': 6, 'log': log, 'logBase': 2}


def hevy_doc():
    return {'id': 'hevy-1', 'name': 'Push', 'source': 'hevy', 'status': 'done', 'assignedFor': '2025-01-02',
            'startedAt': '2025-01-02T10:00:00.000Z', 'finishedAt': '2025-01-02T11:00:00.000Z', 'plan': [], 'diffs': [],
            'exercises': [], 'nextExId': 1, 'logBase': 0,
            'log': [ex('u-m1', 'Bench Press (Barbell)', [s(10, 95, True, 'warmup'), s(5, 185, True, 'failure, RPE 9.5'),
                                                          s(5, 185, True)], custom_name='Hevy')]}


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.issues = Counter()
        self.rows = rows_from_doc(wilo_doc(), self.issues)
        self.by_key = {x['key']: x for x in self.rows['exercises']}

    def test_every_exercise_ever_planned_or_logged_gets_a_row(self):
        self.assertEqual([x['key'] for x in self.rows['exercises']], ['u-1', 'u-2', 'x1', 'x4', 'x5', 'x2', 'x3'])
        self.assertEqual(self.issues, Counter())

    def test_status_and_origin(self):
        st = {k: (x['origin'], x['status'], x['replaced_by']) for k, x in self.by_key.items()}
        self.assertEqual(st, {'u-1': ('user', 'active', None), 'u-2': ('user', 'removed', None),
                              'x1': ('plan', 'active', None), 'x4': ('plan', 'active', None),
                              'x5': ('plan', 'active', None), 'x2': ('plan', 'removed', None),
                              'x3': ('plan', 'replaced', 'x5')})

    def test_plan_and_actual_side_by_side(self):
        sets = self.by_key['x1']['sets']
        self.assertEqual([(r['planned_reps'], r['planned_lbs'], r['reps'], r['lbs'], r['done']) for r in sets],
                         [(3, 120, 3, 120, True), (3, 120, 3, 120, False), (None, None, 2, 120, True)])
        self.assertEqual(sets[2]['tags'], {'Side': 'L'})
        self.assertEqual(self.by_key['x1']['note'], 'felt good')

    def test_skipped_planned_set_stays(self):
        x2 = self.by_key['x2']   # removed before anything was logged: planned sets, nothing done
        self.assertEqual([(r['planned_reps'], r['done']) for r in x2['sets']], [(10, False)])
        self.assertEqual((x2['cue'], x2['tag_keys']), ('slow', ['Grip']))

    def test_timed_comes_from_the_plan(self):
        x5 = self.by_key['x5']
        self.assertTrue(x5['timed'])
        self.assertEqual([(r['planned_seconds'], r['seconds'], r['reps']) for r in x5['sets']], [(20, 25, None), (20, None, None)])

    def test_user_typed_name_kept_exactly(self):
        u1 = self.by_key['u-1']
        self.assertEqual(u1['typed_name'], 'Calf raise ')
        self.assertEqual([r['lbs'] for r in u1['sets']], [0, None])
        self.assertEqual(u1['media'], [{'type': 'video'}])

    def test_diffs_become_edit_lines(self):
        lines = [(e['target'], e['field'], e['old'], e['new']) for e in self.rows['edits']]
        self.assertIn((('workout_exercise', 'x2'), 'status', 'active', 'removed'), lines)
        self.assertIn((('workout_exercise', 'x3'), 'status', 'active', 'replaced'), lines)
        self.assertIn((('workout_exercise', 'x4'), 'position', 2, 0), lines)
        self.assertIn((('workout', None), 'name', None, 'Legs+'), lines)
        self.assertEqual([e['field'] for e in self.rows['edits']].count('created'), 2)  # add + replace
        self.assertTrue(all(e['by'] == 'wilo' for e in self.rows['edits']))

    def test_workout_row(self):
        w = self.rows['workout']
        self.assertEqual((w['source'], w['planned_by'], str(w['date']), w['rating']), ('wilo', 'wilo', '2026-11-01', '4'))

    def test_counts_in_matches_rows(self):
        want = counts_in(wilo_doc())
        self.assertEqual(want['exercises'], len(self.rows['exercises']))
        self.assertEqual(want['sets'], sum(len(x['sets']) for x in self.rows['exercises']))
        self.assertEqual(want['done sets'], sum(r['done'] for x in self.rows['exercises'] for r in x['sets']))

    def test_hevy(self):
        rows = rows_from_doc(hevy_doc())
        (x,) = rows['exercises']
        self.assertEqual([r['tags'] for r in x['sets']], [{'type': 'warmup'}, {'type': 'failure', 'rpe': '9.5'}, {}])
        self.assertEqual((x['origin'], x['tag_keys'], rows['workout']['planned_by']), ('user', [], None))
        self.assertEqual([(e['target'], e['field'], e['by']) for e in rows['edits']], [(('workout', None), 'imported', 'user')])

    def test_hevy_tags(self):
        self.assertEqual(hevy_tags('dropset, 0.04 km, RPE 8, odd'),
                         {'type': 'dropset', 'distance': '0.04 km', 'rpe': '8', 'hevy': 'odd'})

    def test_odd_values_are_counted(self):
        doc = hevy_doc()
        doc['log'][0]['sets'][0]['lbs'] = 'heavy'
        doc['log'][0]['fallback'] = {'name': 'x'}
        doc['extra'] = 1
        issues = Counter()
        rows_from_doc(doc, issues)
        self.assertEqual(issues, Counter({'lbs: not a number': 1, 'exercise field not kept: fallback': 1,
                                          'workout field not kept: extra': 1}))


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
        self.conn.execute('TRUNCATE public.workouts, training.edits, training.sets, training.workout_exercises, '
                          'training.workouts, training.lift_names, training.lift_groups, training.lifts RESTART IDENTITY')

    def seed(self, *docs):
        from psycopg.types.json import Jsonb
        for doc in docs:
            self.conn.execute('INSERT INTO public.workouts (uid, doc_id, data) VALUES (%s, %s, %s)',
                              ['u1', doc['id'], Jsonb(doc)])

    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM training.{table}').fetchone()[0]

    def test_load_checks_and_reloads(self):
        self.seed(wilo_doc(), hevy_doc())
        lift = self.conn.execute("INSERT INTO training.lifts (name) VALUES ('Bench Press (Barbell)') RETURNING id").fetchone()[0]
        out = []
        result = training_load.load(self.conn, out.append)
        self.assertEqual(result['check']['hevy']['sets'], (3, 3))
        self.assertEqual(result['check']['wilo']['exercises'], (7, 7))
        self.assertTrue(any('wilo' in line and 'done sets' in line for line in out))
        self.assertFalse(any('u1' in line or 'Squat' in line for line in out))  # counts only
        self.assertEqual(self.conn.execute('SELECT lift_id FROM training.workout_exercises WHERE ex_key = %s',
                                           ['u-m1']).fetchone()[0], lift)
        replaced = self.conn.execute("SELECT r.ex_key FROM training.workout_exercises x JOIN training.workout_exercises r "
                                     "ON r.id = x.replaced_by WHERE x.ex_key = 'x3'").fetchone()[0]
        self.assertEqual(replaced, 'x5')
        before = (self.count('workouts'), self.count('sets'), self.count('edits'))
        training_load.load(self.conn, lambda _: None)
        self.assertEqual((self.count('workouts'), self.count('sets'), self.count('edits')), before)
        self.assertEqual(self.count('lifts'), 1)  # the catalog is kept, never filled from names

    def test_mismatch_rolls_back(self):
        self.seed(hevy_doc())
        training_load.load(self.conn, lambda _: None)
        self.seed(wilo_doc())
        with mock.patch.object(training_load, 'counts_in', lambda doc: {'workouts': 1, 'exercises': 99}):
            with self.assertRaisesRegex(RuntimeError, 'COUNT MISMATCH'):
                training_load.load(self.conn, lambda _: None)
        self.assertEqual(self.count('workouts'), 1)  # still the first load

    def test_records_view(self):
        self.seed(hevy_doc())
        training_load.load(self.conn, lambda _: None)
        rows = self.conn.execute('SELECT reps, lbs FROM training.records ORDER BY reps').fetchall()
        self.assertEqual([(int(r), float(l)) for r, l in rows], [(5, 185.0), (10, 95.0)])  # warmups count (005)

    def test_write(self):
        from wilo.training import Who, write
        coach = Who('wilo', 'chat', chat_thread_id='c1', chat_turn=3, reason='knee')
        me = Who('user', 'tracker')
        wid = write(self.conn, coach, 'workout', uid='u1', doc_id='new', name='Day 1', date='2026-12-01')
        xid = write(self.conn, coach, 'workout_exercise', workout_id=wid, position=0, typed_name='Squat')
        sid = write(self.conn, coach, 'set', workout_exercise_id=xid, position=0, planned_reps=5, planned_lbs=100)
        write(self.conn, me, 'set', sid, reps=5, lbs=100, done=True)
        write(self.conn, me, 'set', sid, reps=5)  # no change, no line
        write(self.conn, coach, 'workout_exercise', xid, status='removed')
        lines = self.conn.execute('SELECT by, source, chat_turn, target_kind, field, old, new, reason FROM training.edits '
                                  'ORDER BY id').fetchall()
        self.assertEqual([(l[3], l[4]) for l in lines],
                         [('workout', 'created'), ('workout_exercise', 'created'), ('set', 'created'),
                          ('set', 'done'), ('set', 'done_at'), ('set', 'lbs'), ('set', 'reps'),
                          ('workout_exercise', 'status')])
        self.assertEqual(lines[0][:3], ('wilo', 'chat', 3))
        self.assertEqual({k: lines[0][6][k] for k in ('name', 'date')}, {'name': 'Day 1', 'date': '2026-12-01'})
        self.assertIn('created_at', lines[0][6])
        self.assertEqual(lines[5][5:7], (None, 100))
        self.assertEqual(lines[-1][5:8], ('active', 'removed', 'knee'))
        planned, done, done_at = self.conn.execute(
            'SELECT planned_reps, done, done_at FROM training.sets WHERE id = %s', [sid]).fetchone()
        self.assertEqual((planned, done, done_at is not None), (5, True, True))

    def test_write_refuses_and_leaves_nothing(self):
        from wilo.training import Who, write
        me = Who('user', 'tracker')
        wid = write(self.conn, me, 'workout', uid='u1', doc_id='w')
        n = self.count('edits')
        with self.assertRaises(ValueError):
            write(self.conn, me, 'workout', wid, uid='someone else')
        with self.assertRaises(LookupError):
            write(self.conn, me, 'set', 999, done=True)
        with self.assertRaises(Exception):  # a bad status fails the row's check: no edit line either
            write(self.conn, me, 'workout', wid, status='nope')
        self.assertEqual(self.count('edits'), n)


if __name__ == '__main__':
    unittest.main()
