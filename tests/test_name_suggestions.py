"""scripts/name_suggestions.py --review: a person's reviewed CSV overwrites the suggestions (#241)."""

import csv
import importlib.util
import tempfile
from pathlib import Path

from pg_testdb import DatabaseTestCase

spec = importlib.util.spec_from_file_location('name_suggestions', Path(__file__).parent.parent / 'scripts/name_suggestions.py')
ns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ns)

FIELDS = ['suggested_name', 'typed_name', 'uses', 'movement', 'angle', 'equipment', 'modifiers', 'confidence',
          'status', 'note']


class ReviewTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        for typed, name in (('Sumo Deadlift', 'Deadlift (Barbell)'), ('Bench press ', 'Bench Press (Barbell)'),
                            ('curl', 'Bicep Curl')):
            self.conn.execute("INSERT INTO training.name_suggestions (typed_name, uses, suggested_name, suggested_by) "
                              "VALUES (%s, 1, %s, 'claude')", [typed, name])

    def csv(self, rows):
        f = tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False, newline='')
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows({k: r.get(k, '') for k in FIELDS} for r in rows)
        f.close()
        return f.name

    def test_applies_reviewed_rows_and_skips_the_rest(self):
        path = self.csv([
            {'typed_name': 'Sumo Deadlift', 'suggested_name': 'Sumo Deadlift (Barbell)', 'movement': 'hinge',
             'equipment': 'barbell', 'modifiers': 'sumo;paused', 'confidence': 'high', 'status': 'fixed'},
            {'typed_name': 'Bench press ', 'suggested_name': 'Bench Press (Barbell)', 'status': 'accepted'},
            {'typed_name': 'curl', 'suggested_name': 'Hammer Curl', 'status': 'suggested'},
            {'typed_name': 'Nobody typed this', 'suggested_name': 'X', 'status': 'accepted'},
        ])
        applied, skipped, unknown = ns.review(self.conn, path)
        self.assertEqual((applied, skipped, unknown), (2, 1, ['Nobody typed this']))
        rows = {r[0]: r[1:] for r in self.conn.execute(
            'SELECT typed_name, suggested_name, modifiers, status, reviewed_at IS NOT NULL FROM training.name_suggestions')}
        self.assertEqual(rows['Sumo Deadlift'], ('Sumo Deadlift (Barbell)', ['sumo', 'paused'], 'fixed', True))
        self.assertEqual(rows['Bench press '], ('Bench Press (Barbell)', [], 'accepted', True))  # trailing space kept
        self.assertEqual(rows['curl'], ('Bicep Curl', [], 'suggested', False))
