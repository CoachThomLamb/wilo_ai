"""Tests for wilo/training.py's write(), the one way to change the training tables, on a throwaway Postgres (see
tests/pg_testdb.py)."""

import unittest

from pg_testdb import DatabaseTestCase


class WriteTest(DatabaseTestCase):
    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM training.{table}').fetchone()[0]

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
