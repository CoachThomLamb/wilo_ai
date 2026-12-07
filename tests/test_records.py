"""Tests for training.records (#241, migrations/001_training.sql): the view gives the same Pareto front as the
app's rule (wilo/data.py merge_records), with variations split out. On a throwaway Postgres (see
tests/pg_testdb.py). Every doc here is made up."""

import json
import unittest
from pathlib import Path

from pg_testdb import DatabaseTestCase
from test_training import ex, hevy_doc, s, wilo_doc
from wilo import data, training_load

CASES = json.loads((Path(__file__).parent / 'fixtures' / 'records_cases.json').read_text())['cases']


def front(records):
    """merge_records' {key: [{lbs, reps}]} -> {key: {(lbs, reps)}} as floats, to compare with the view."""
    return {k: {(float(p['lbs']), float(p['reps'])) for p in v} for k, v in records.items()}


class RecordsTest(DatabaseTestCase):
    def view(self, uid):
        """{record_key: {(lbs, reps)}} for a user with no variations, or {(record_key, variation): ...} if any."""
        out = {}
        rows = self.conn.execute('SELECT record_key, variation, lbs, reps FROM training.records WHERE uid = %s',
                                 [uid]).fetchall()
        split = any(v for _, v, _, _ in rows)
        for key, variation, lbs, reps in rows:
            k = (key, json.dumps(variation, sort_keys=True)) if split else key
            out.setdefault(k, set()).add((float(lbs), float(reps)))
        return out

    def load_workouts(self, docs_by_uid):
        training_load.load(self.conn, [(uid, d['id'], d) for uid, ds in docs_by_uid.items() for d in ds],
                           lambda _: None)

    @staticmethod
    def plain_case(log):
        """No variation (a custom value that isn't a side): where the view and merge_records agree."""
        return not any(x.get('custom_name') and s_.get('custom') not in (None, '') and not data._side(s_.get('custom'))
                       for x in log for s_ in x.get('sets') or [])

    def test_one_records_view(self):
        views = {r[0] for r in self.conn.execute("SELECT viewname FROM pg_views WHERE schemaname = 'training'")}
        self.assertEqual(views, {'records'})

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
