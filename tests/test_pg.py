"""Tests for wilo/pg.py and wilo/pg_load.py (#241): values, migrations, the schema (modeled tables only), and
Firestore -> Postgres end to end on a stand-in Firestore. The database parts need a throwaway Postgres (see
tests/pg_testdb.py). Every doc here is made up."""

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from pg_testdb import DatabaseTestCase
from test_app import media, profiles, users
from test_training import hevy_doc, wilo_doc
from test_traces import thread
from wilo import pg, pg_load


class FakeFirestore:
    """Read-only stand-in: {path: doc}, with collection(), collection_group() and count() as pg_load uses them."""

    def __init__(self, store):
        self.store = store

    def _query(self, match):
        snaps = [SimpleNamespace(id=p.rsplit('/', 1)[1], reference=SimpleNamespace(path=p), to_dict=lambda d=d: dict(d))
                 for p, d in sorted(self.store.items()) if match(p.split('/'))]
        agg = SimpleNamespace(value=len(snaps))
        return SimpleNamespace(stream=lambda: snaps, count=lambda: SimpleNamespace(get=lambda: [[agg]]))

    def collection(self, name):
        return self._query(lambda parts: len(parts) == 2 and parts[0] == name)

    def collection_group(self, name):
        return self._query(lambda parts: parts[-2] == name)


def firestore():
    """A small Firestore: two users with workouts, a profile, the coach's records doc, a chat with a rating, demo
    media, plus the collections the loader must leave alone (days, todos, OAuth, spend, the old backups)."""
    at = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    store = {f'users/{uid}': {**u, 'createdAt': at} for uid, u in users().items()}  # a real Timestamp, as Firestore has
    store.update({f'users/{uid}/coach/profile': p for uid, p in profiles().items()})
    store['users/u1/coach/records'] = {'exercises': {}}
    store['users/u1/workouts/w1'] = wilo_doc()
    store['users/u2/workouts/hevy-1'] = hevy_doc()
    store.update({f'exercise_media/{k}': m for k, m in media().items()})
    turns, usages = thread()
    store['chat_threads/c1'] = {'uid': 'u1', 'createdAt': '2026-06-01T10:00:00+00:00', 'context': 'x'}
    store.update({f'chat_threads/c1/turns/{k}': {'at': a, 'messages': json.dumps(m)} for k, (a, m) in turns.items()})
    store.update({f'chat_threads/c1/usage/{a}': {'uid': 'u1', 'at': a, 'calls': c} for a, c in usages.items()})
    store['chat_feedback/c1'] = {'uid': 'u1', 'chatId': 'c1', 'rating': 'great', 'at': '2026-11-01T10:10:00Z'}
    store.update({'users/u1/days/2026-11-01': {'morning': 'x'}, 'users/u1/todos/t1': {'text': 'x'},
                  'users/u1/assigned/a1': {'old': True}, 'oauth_codes/k': {'uid': 'u1'},
                  'chat_spend/u1': {'usd': 1.5}, 'chat_usage/u1_2026-11-01': {'count': 4}})
    return FakeFirestore(store)


class NoDatabaseTest(unittest.TestCase):
    def test_plain_values(self):
        at = datetime(2026, 11, 25, 21, 0, 0, 123456, tzinfo=timezone.utc)
        self.assertEqual(pg.plain({'at': at, 'xs': (1, b'hi')}), {'at': '2026-11-25T21:00:00.123Z', 'xs': [1, 'aGk=']})

    def test_read_firestore_reads_only_what_is_modeled(self):
        docs = pg_load.read_firestore(firestore())
        self.assertEqual(sorted(docs['users']), ['u1', 'u2', 'u3'])
        self.assertEqual(docs['users']['u1']['createdAt'], '2026-10-01T09:00:00.000Z')
        self.assertEqual(sorted(docs['profiles']), ['u1', 'u2'])  # not the records doc
        self.assertEqual(sorted((uid, i) for uid, i, _ in docs['workouts']), [('u1', 'w1'), ('u2', 'hevy-1')])
        self.assertEqual(sorted(docs['media']), ['back-squat', 'plank'])
        self.assertEqual(list(docs['threads']), ['c1'])
        self.assertEqual((len(docs['threads']['c1']['turns']), len(docs['threads']['c1']['usage'])), (4, 4))
        self.assertEqual(list(docs['feedback']), ['c1'])
        self.assertNotIn('todos', json.dumps(docs))

    def test_count_firestore(self):
        counts = pg_load.count_firestore(firestore())
        self.assertEqual((counts['users'], counts['*/workouts'], counts['*/turns'], counts['*/coach']), (3, 2, 4, 3))


class DatabaseTest(DatabaseTestCase):
    def test_migrations_apply_once(self):
        pg.migrate(self.conn)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM schema_migrations').fetchone()[0],
                         len(list(pg.MIGRATIONS.glob('*.sql'))))

    def test_modeled_tables_only(self):
        """No JSON copy of Firestore: public holds only the migrations log, and these are all the tables."""
        tables = {f'{s}.{t}' for s, t in self.conn.execute(
            "SELECT schemaname, tablename FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')")}
        self.assertEqual(tables, {
            'public.schema_migrations',
            'training.lifts', 'training.lift_groups', 'training.lift_names', 'training.workouts',
            'training.workout_exercises', 'training.sets', 'training.edits', 'training.name_suggestions',
            'traces.threads', 'traces.turns', 'traces.llm_calls', 'traces.tool_calls', 'traces.feedback',
            'app.users', 'app.coach_profiles', 'app.exercise_media', 'app.plans', 'app.stripe_events'})

    def test_every_traces_table_has_uid(self):
        missing = self.conn.execute(
            "SELECT table_name FROM information_schema.tables t WHERE table_schema = 'traces' AND NOT EXISTS "
            "(SELECT 1 FROM information_schema.columns c WHERE c.table_schema = 'traces' "
            "AND c.table_name = t.table_name AND c.column_name = 'uid')").fetchall()
        self.assertEqual(missing, [])

    def test_firestore_to_postgres(self):
        out = []
        docs = pg_load.read_firestore(firestore())
        first = pg_load.load_all(self.conn, docs, out.append)
        self.assertFalse(any('u1' in line or 'Ann' in line or 'plan my day' in line for line in out))  # counts only
        counts = lambda: self.conn.execute(
            'SELECT (SELECT count(*) FROM app.users), (SELECT count(*) FROM app.coach_profiles), '
            '(SELECT count(*) FROM app.exercise_media), (SELECT count(*) FROM training.workouts), '
            '(SELECT count(*) FROM training.sets), (SELECT count(*) FROM traces.turns), '
            '(SELECT count(*) FROM traces.llm_calls), (SELECT count(*) FROM traces.tool_calls), '
            '(SELECT count(*) FROM traces.feedback)').fetchone()
        self.assertEqual(counts(), (3, 2, 2, 2, 14, 5, 6, 3, 1))
        self.assertEqual(first['traces']['added']['turns'], 5)
        again = pg_load.load_all(self.conn, pg_load.read_firestore(firestore()), lambda _: None)
        self.assertEqual(counts(), (3, 2, 2, 2, 14, 5, 6, 3, 1))  # idempotent
        self.assertEqual(again['traces']['added'], {})


if __name__ == '__main__':
    unittest.main()
