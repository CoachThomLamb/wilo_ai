"""Tests for users, the coach profile and exercise media (#241, migrations/004_app.sql), on a throwaway Postgres
(see tests/pg_testdb.py). Every user and doc here is made up."""

import unittest

from pg_testdb import DatabaseTestCase
from wilo import app_load


def user(name):
    return {'name': name, 'email': f'{name.lower()}@example.com', 'photo': 'https://example.com/p.png',
            'createdAt': '2026-10-01T09:00:00.000Z', 'lastSignIn': '2026-11-01T09:00:00.000Z'}


def users():
    return {'u1': user('Ann'), 'u2': user('Bo'), 'u3': user('Cy')}


def profiles():
    return {'u1': {'preferences': '- 2026-11-01: mornings', 'limitations': '- 2026-11-01: left knee',
                   'plan': '- 2026-11-01: 3 days', 'notes': '- 2026-11-01: new', 'updatedAt': '2026-11-01T09:00:00.000Z'},
            'u2': {'notes': '- 2026-11-02: hi', 'plan': '  ', 'updatedAt': '2026-11-02T09:00:00.000Z'}}


def media():
    return {'back-squat': {'name': 'Back squat', 'key': 'demos/back-squat/1.mp4', 'type': 'video', 'by': 'u1',
                           'at': '2026-11-03T09:00:00+00:00'},
            'plank': {'name': 'Plank', 'key': 'demos/plank/1.jpg', 'type': 'image', 'by': 'u1',
                      'at': '2026-11-03T09:00:00+00:00'}}


class DatabaseTest(DatabaseTestCase):
    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM app.{table}').fetchone()[0]

    def load(self, u=None, p=None, m=None, out=lambda _: None):
        return app_load.load(self.conn, users() if u is None else u, profiles() if p is None else p,
                             media() if m is None else m, out)

    def test_migration_applied(self):
        tables = {r[0] for r in self.conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'app'")}
        self.assertEqual(tables, {'users', 'coach_profiles', 'exercise_media', 'plans', 'stripe_events'})

    def test_load_is_idempotent(self):
        out = []
        report = self.load(out=out.append)
        self.assertEqual((report['users'], report['profiles'], report['media']), (3, 2, 2))
        self.assertFalse(any('u1' in line or 'Ann' in line or 'knee' in line for line in out))  # counts only
        row = self.conn.execute("SELECT name, email, created_at, last_sign_in FROM app.users WHERE uid = 'u1'").fetchone()
        self.assertEqual(row[:2], ('Ann', 'ann@example.com'))
        self.assertEqual((row[2].isoformat(), row[3].isoformat()), ('2026-10-01T09:00:00+00:00', '2026-11-01T09:00:00+00:00'))
        self.load()
        self.assertEqual((self.count('users'), self.count('coach_profiles'), self.count('exercise_media')), (3, 2, 2))

    def test_reload_follows_firestore(self):
        self.load()
        p = profiles()
        p['u2']['plan'] = '- new plan'
        del p['u1']
        m = media()
        del m['plank']
        report = self.load(p=p, m=m)
        self.assertEqual(report['deleted profiles'], 1)
        self.assertEqual(self.conn.execute('SELECT uid, plan FROM app.coach_profiles').fetchall(), [('u2', '- new plan')])
        self.assertEqual(self.conn.execute('SELECT slug FROM app.exercise_media').fetchall(), [('back-squat',)])

    def test_missing_sections_are_null(self):
        self.load()
        row = self.conn.execute("SELECT preferences, limitations, plan, notes FROM app.coach_profiles WHERE uid = 'u2'").fetchone()
        self.assertEqual(row, (None, None, None, '- 2026-11-02: hi'))  # missing, missing, blank, kept as written

    def test_skips_orphans_and_bad_media(self):
        m = media()
        m['odd'] = {'name': 'Odd', 'key': 'demos/odd/1.gif', 'type': 'gif'}
        report = self.load(p={**profiles(), 'ghost': {'notes': 'x'}}, m=m)
        self.assertEqual((report['profiles with no user (skipped)'], report['media with no key or type (skipped)']), (1, 1))
        self.assertEqual((self.count('coach_profiles'), self.count('exercise_media')), (2, 2))

    def test_deleting_a_user_takes_the_profile(self):
        self.load()
        self.conn.execute("DELETE FROM app.users WHERE uid = 'u1'")
        self.assertEqual(self.conn.execute('SELECT uid FROM app.coach_profiles').fetchall(), [('u2',)])


if __name__ == '__main__':
    unittest.main()
