"""Tests for users, the coach profile and the personal-records view (#241, migrations/005_users_coach.sql), on a
throwaway Postgres (WILO_TEST_DATABASE_URL, see tests/pg_fake.py). Every user and doc here is made up."""

import json
import os
import unittest
from pathlib import Path

from test_training import ex, hevy_doc, s, wilo_doc
from wilo import data, training_load, users_load

URL = os.environ.get('WILO_TEST_DATABASE_URL')
CASES = json.loads((Path(__file__).parent / 'fixtures' / 'records_cases.json').read_text())['cases']


def user(name):
    return {'name': name, 'email': f'{name.lower()}@example.com', 'photo': 'https://example.com/p.png',
            'createdAt': '2026-10-01T09:00:00.000Z', 'lastSignIn': '2026-11-01T09:00:00.000Z'}


def front(records):
    """merge_records' {key: [{lbs, reps}]} -> {key: {(lbs, reps)}} as floats, to compare with the view."""
    return {k: {(float(p['lbs']), float(p['reps'])) for p in v} for k, v in records.items()}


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
        self.conn.execute('TRUNCATE public.users, public.coach, public.workouts, app.users, app.coach_profiles, '
                          'training.edits, training.sets, training.workout_exercises, training.workouts '
                          'RESTART IDENTITY CASCADE')

    def seed_users(self):
        from psycopg.types.json import Jsonb
        for uid, name in (('u1', 'Ann'), ('u2', 'Bo'), ('u3', 'Cy')):
            self.conn.execute('INSERT INTO public.users (doc_id, data) VALUES (%s, %s)', [uid, Jsonb(user(name))])
        profiles = {'u1': {'preferences': '- 2026-11-01: mornings', 'limitations': '- 2026-11-01: left knee',
                           'plan': '- 2026-11-01: 3 days', 'notes': '- 2026-11-01: new', 'updatedAt': '2026-11-01T09:00:00.000Z'},
                    'u2': {'notes': '- 2026-11-02: hi', 'plan': '  ', 'updatedAt': '2026-11-02T09:00:00.000Z'}}
        for uid, doc in profiles.items():
            self.conn.execute("INSERT INTO public.coach (uid, doc_id, data) VALUES (%s, 'profile', %s)", [uid, Jsonb(doc)])
        self.conn.execute("INSERT INTO public.coach (uid, doc_id, data) VALUES ('u1', 'records', %s)",
                          [Jsonb({'exercises': {}})])

    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM app.{table}').fetchone()[0]

    def test_migration_applied(self):
        tables = {r[0] for r in self.conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'app'")}
        self.assertEqual(tables, {'users', 'coach_profiles'})
        self.assertTrue(self.conn.execute("SELECT 1 FROM schema_migrations WHERE version = '005_users_coach'").fetchone())
        views = {r[0] for r in self.conn.execute("SELECT viewname FROM pg_views WHERE schemaname = 'training'")}
        self.assertEqual(views, {'records'})  # one records view

    def test_load_is_idempotent(self):
        self.seed_users()
        out = []
        report = users_load.load(self.conn, out.append)
        self.assertEqual((report['users'], report['profiles']), (3, 2))
        self.assertFalse(any('u1' in line or 'Ann' in line or 'knee' in line for line in out))  # counts only
        row = self.conn.execute("SELECT name, email, created_at, last_sign_in FROM app.users WHERE uid = 'u1'").fetchone()
        self.assertEqual(row[:2], ('Ann', 'ann@example.com'))
        self.assertEqual((row[2].isoformat(), row[3].isoformat()), ('2026-10-01T09:00:00+00:00', '2026-11-01T09:00:00+00:00'))
        users_load.load(self.conn, lambda _: None)
        self.assertEqual((self.count('users'), self.count('coach_profiles')), (3, 2))

    def test_reload_follows_the_copy(self):
        self.seed_users()
        users_load.load(self.conn, lambda _: None)
        self.conn.execute("UPDATE public.coach SET data = data || '{\"plan\": \"- new plan\"}' WHERE uid = 'u2'")
        self.conn.execute("DELETE FROM public.coach WHERE uid = 'u1' AND doc_id = 'profile'")
        report = users_load.load(self.conn, lambda _: None)
        self.assertEqual(report['deleted profiles'], 1)
        self.assertEqual(self.conn.execute("SELECT uid, plan FROM app.coach_profiles").fetchall(), [('u2', '- new plan')])

    def test_missing_sections_are_null(self):
        self.seed_users()
        users_load.load(self.conn, lambda _: None)
        row = self.conn.execute("SELECT preferences, limitations, plan, notes FROM app.coach_profiles WHERE uid = 'u2'").fetchone()
        self.assertEqual(row, (None, None, None, '- 2026-11-02: hi'))  # missing, missing, blank, kept as written
        full = self.conn.execute("SELECT limitations FROM app.coach_profiles WHERE uid = 'u1'").fetchone()[0]
        self.assertEqual(full, '- 2026-11-01: left knee')

    def test_deleting_a_user_takes_the_profile(self):
        self.seed_users()
        users_load.load(self.conn, lambda _: None)
        self.conn.execute("DELETE FROM app.users WHERE uid = 'u1'")
        self.assertEqual(self.conn.execute("SELECT uid FROM app.coach_profiles").fetchall(), [('u2',)])

    # ---- training.records ---------------------------------------------------

    def view(self, uid):
        """{record_key: {(lbs, reps)}} for a user with no variations, or {(record_key, variation): ...} if any."""
        out = {}
        rows = self.conn.execute('SELECT record_key, variation, lbs, reps FROM training.records WHERE uid = %s', [uid])
        rows = rows.fetchall()
        split = any(v for _, v, _, _ in rows)
        for key, variation, lbs, reps in rows:
            k = (key, json.dumps(variation, sort_keys=True)) if split else key
            out.setdefault(k, set()).add((float(lbs), float(reps)))
        return out

    def load_workouts(self, docs_by_uid):
        from psycopg.types.json import Jsonb
        for uid, docs in docs_by_uid.items():
            for doc in docs:
                self.conn.execute('INSERT INTO public.workouts (uid, doc_id, data) VALUES (%s, %s, %s)',
                                  [uid, doc['id'], Jsonb(doc)])
        training_load.load(self.conn, lambda _: None)

    @staticmethod
    def plain_case(log):
        """No variation (a custom value that isn't a side): where the view and merge_records agree."""
        return not any(x.get('custom_name') and s_.get('custom') not in (None, '') and not data._side(s_.get('custom'))
                       for x in log for s_ in x.get('sets') or [])

    def test_records_view_matches_merge_records(self):
        """Each shared record case's log as one workout: the view's front is merge_records' front."""
        cases = [c for c in CASES if self.plain_case(c['log'])]
        self.assertGreaterEqual(len(cases), len(CASES) - 1)
        docs = {f'case{i}': [{'id': 'w1', 'status': 'done', 'assignedFor': '2026-11-01',
                              'log': [{**x, 'exId': f'u-{j}'} for j, x in enumerate(c['log'])]}]
                for i, c in enumerate(cases)}
        docs['real'] = [wilo_doc()]
        self.load_workouts(docs)
        for i, case in enumerate(cases):
            with self.subTest(case['name']):
                want, _ = data.merge_records({}, case['log'])
                self.assertEqual(self.view(f'case{i}'), front(want))
        want, _ = data.merge_records({}, wilo_doc()['log'])
        self.assertEqual(self.view('real'), front(want))
        self.assertIn('squat|left', want)  # the side came through the tag columns

    def test_warmups_count(self):
        self.load_workouts({'u1': [hevy_doc()]})  # warmup 95x10, then 185x5 twice: the warmup counts like any set
        self.assertEqual(self.view('u1'), {'bench press (barbell)|': {(95.0, 10.0), (185.0, 5.0)}})

    def test_variations_split(self):
        """A custom value that isn't a side is a variation, with its own front; a side isn't (it's in the key)."""
        doc = {'id': 'w1', 'status': 'done', 'assignedFor': '2026-11-01', 'log': [
            ex('u-1', 'Squat', [s(5, 100, True, 'box'), s(5, 120, True), s(3, 90, True, 'box'), s(5, 120, True, 'L')],
               custom_name='Grip')]}
        self.load_workouts({'u1': [doc]})
        self.assertEqual(self.view('u1'), {('squat|', '{"Grip": "box"}'): {(100.0, 5.0)},
                                           ('squat|', '{}'): {(120.0, 5.0)},
                                           ('squat|left', '{}'): {(120.0, 5.0)}})

    def test_records_across_workouts(self):
        """Later workouts beat or don't beat earlier ones; the first day a record set was done comes along."""
        w = lambda doc_id, day, sets: {'id': doc_id, 'status': 'done', 'assignedFor': day,
                                       'log': [ex('u-1', 'Bench', sets)]}
        docs = [w('a', '2026-11-01', [s(10, 20, True), s(5, 30, True)]),
                w('b', '2026-11-08', [s(10, 20, True), s(11, 20, True), s(4, 30, True)]),
                w('c', '2026-11-15', [s(5, 35, True), s(12, 25, False)])]
        self.load_workouts({'u1': docs})
        want = {}
        for doc in docs:
            want, _ = data.merge_records(want, doc['log'])
        self.assertEqual(self.view('u1'), front(want))
        self.assertEqual(front(want), {'bench|': {(20.0, 11.0), (35.0, 5.0)}})
        days = self.conn.execute('SELECT reps, first_date::text, name FROM training.records ORDER BY reps').fetchall()
        self.assertEqual([(int(r), d, n) for r, d, n in days], [(5, '2026-11-15', 'Bench'), (11, '2026-11-08', 'Bench')])

if __name__ == '__main__':
    unittest.main()
