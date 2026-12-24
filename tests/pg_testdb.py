"""A throwaway Postgres for the #241 tests: set WILO_TEST_DATABASE_URL (CI does, see .github/workflows/tests.yml).
Without it the database tests are skipped. Every table is emptied before each test: never point it at a real one.

    docker run -d --rm --name wilo-pg-test -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine
    WILO_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres .venv/bin/python -m unittest discover -s tests
"""

import os
import unittest

URL = os.environ.get('WILO_TEST_DATABASE_URL')
SCHEMAS = ('training', 'traces', 'app')


class DatabaseTestCase(unittest.TestCase):
    """One connection per test class (migrations applied, autocommit); every table emptied before each test."""

    @classmethod
    def setUpClass(cls):
        if not URL:
            raise unittest.SkipTest('set WILO_TEST_DATABASE_URL to a throwaway Postgres')
        from wilo import pg
        cls.conn = pg.connect(URL)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        tables = [f'"{s}"."{t}"' for s, t in self.conn.execute(
            'SELECT schemaname, tablename FROM pg_tables WHERE schemaname = ANY(%s)', [list(SCHEMAS)])]
        self.conn.execute('TRUNCATE ' + ', '.join(tables) + ' RESTART IDENTITY CASCADE')

    def seed(self, docs):
        """Replace every workout with docs: {(uid, doc_id): a doc in the tracker's shape}, written the way the app
        writes them. A plan is the coach's assign (its exIds are x1, x2, ... in order); an exercise in the plan but not in 'exercises' was
        taken out before logging (the coach's change); the log, status and finishedAt are the tracker's save."""
        from datetime import datetime, timezone
        from wilo import data, training
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.conn.execute('DELETE FROM training.workouts')
        for (uid, key), d in docs.items():
            day = d.get('assignedFor') or (d.get('finishedAt') or '')[:10]
            plan = d.get('plan') or []
            if plan:
                w = data.assign(self.conn, uid, day, d['name'], [_planned(x) for x in plan], True, now)
                assert w['ok'], w
                self.conn.execute('UPDATE training.workouts SET doc_id = %s WHERE id = %s', [key, w['id']])
                kept = {x['exId'] for x in d.get('exercises', plan)}
                ops = [{'op': 'remove', 'exercise_id': x['id']} for x, p in zip(w['exercises'], plan)
                       if p['exId'] not in kept]
                if ops:
                    assert data.change(self.conn, uid, w['id'], ops, True, now)['ok']
            body = {k: d[k] for k in ('status', 'finishedAt', 'name') if k in d}
            if d.get('log') or not plan:
                body['log'] = d.get('log') or []
            if not plan:
                body['assignedFor'] = day
            if d.get('source') == 'hevy':  # nothing makes these now: a row the Hevy import made, as the tracker edits it
                training.write(self.conn, data.TRACKER, 'workout', uid=uid, doc_id=key, name=d['name'], date=day,
                               status='done', source='hevy', created_at=now)
            if body.get('status', 'planned') != 'planned' or 'log' in body:
                assert data.save_log(self.conn, uid, key, body, now)['ok']


def _planned(x):
    """A tracker plan exercise as the coach's assign takes it."""
    timed, tag = bool(x.get('timed')), x.get('custom_name')
    sets = [{'lbs': s.get('lbs') if s.get('lbs') != '' else None, ('seconds' if timed else 'reps'): s.get('reps'),
             **({'tags': {tag: s['custom']}} if tag and s.get('custom') else {})} for s in x.get('sets') or []]
    return {'name': x['name'], 'timed': timed, **({'tag_keys': [tag]} if tag else {}), 'sets': sets}
