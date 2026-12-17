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
        """Replace every workout with docs: {(uid, doc_id): a doc in the tracker's shape}, loaded as rows the way
        wilo/training_load.py loaded Firestore's."""
        from wilo import training_load
        training_load.load(self.conn, [(u, k, d) for (u, k), d in docs.items()], lambda _: None)
