"""Tests for wilo/pg.py (#241): migrations and the schema (modeled tables only). They need a throwaway Postgres
(see tests/pg_testdb.py)."""

import unittest

from pg_testdb import DatabaseTestCase
from wilo import pg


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
            'app.users', 'app.coach_profiles', 'app.exercise_media'})

    def test_every_traces_table_has_uid(self):
        missing = self.conn.execute(
            "SELECT table_name FROM information_schema.tables t WHERE table_schema = 'traces' AND NOT EXISTS "
            "(SELECT 1 FROM information_schema.columns c WHERE c.table_schema = 'traces' "
            "AND c.table_name = t.table_name AND c.column_name = 'uid')").fetchall()
        self.assertEqual(missing, [])


if __name__ == '__main__':
    unittest.main()
