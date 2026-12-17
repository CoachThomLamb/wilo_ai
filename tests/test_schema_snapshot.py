"""schema.sql is the schema migrations/ builds today (#241). Fails when a migration changed and the snapshot didn't.
Regenerate it with:

    WILO_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres .venv/bin/python scripts/schema_snapshot.py

Needs the throwaway Postgres (tests/pg_testdb.py) and docker (pg_dump runs in postgres:17-alpine; see the script)."""

import difflib
import importlib.util
import unittest
from pathlib import Path

from pg_testdb import URL

spec = importlib.util.spec_from_file_location('schema_snapshot', Path(__file__).parent.parent / 'scripts/schema_snapshot.py')
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)


class SchemaSnapshotTest(unittest.TestCase):
    def test_schema_sql_is_what_migrations_build(self):
        if not URL:
            self.skipTest('set WILO_TEST_DATABASE_URL to a throwaway Postgres')
        built, committed = snapshot.dump(URL), snapshot.SNAPSHOT.read_text()
        if built != committed:
            diff = ''.join(difflib.unified_diff(committed.splitlines(True), built.splitlines(True), 'schema.sql',
                                                'migrations/', n=1))
            self.fail(f'schema.sql is stale; regenerate it (see this test\'s docstring):\n{diff[:4000]}')

    def test_normalize_drops_what_changes_per_run(self):
        dump = ('--\n-- PostgreSQL database dump\n--\n\\restrict abc123\nSET statement_timeout = 0;\n'
                "SELECT pg_catalog.set_config('search_path', '', false);\n\n\n\nCREATE SCHEMA app;\n\n\n"
                'CREATE TABLE app.x (\n    id integer   \n);\n\\unrestrict abc123\n')
        self.assertEqual(snapshot.normalize(dump), snapshot.HEADER + 'CREATE SCHEMA app;\n\nCREATE TABLE app.x (\n'
                                                                     '    id integer\n);\n')


if __name__ == '__main__':
    unittest.main()
