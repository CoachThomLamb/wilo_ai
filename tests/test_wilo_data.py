"""Tests for wilo/data.py that need no database: the workout schema, views and name matching, the records rule, and
todos, days and events (still on Firestore: they get a fake db). The workout and profile functions run on Postgres:
tests/test_data_pg.py.

    .venv/bin/python -m unittest discover tests
"""

import json
import unittest
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

from wilo import data as wilo_data

NOW = datetime(2026, 10, 6, 11, 11, 56, 820000, tzinfo=timezone.utc)

MINIMAL = {'id': 'w1', 'name': 'legs', 'exercises': [
    {'name': 'squats', 'sets': [{'reps': 8, 'done': False}]}]}

# An exercise list the tracker writes as its log, extra fields included.
TRACKER = {'id': 'prog_1', 'name': 'legs-oct-6', 'finishedAt': '2026-10-06T13:16:29.498Z', 'exercises': [
    {'instanceId': 'ex1', 'exId': 'step-up', 'name': 'step up', 'timed': False, 'cue': '', 'note': 'felt good',
     'custom_name': 'Risers', 'fallback': None, 'swapped': False,
     'sets': [{'lbs': '', 'reps': 8, 'done': True, 'custom': '3'}, {'lbs': 30, 'reps': 6, 'done': False, 'custom': '4'}]}]}


class Snap:
    def __init__(self, key, data):
        self.id, self.exists, self._data = key.rsplit('/', 1)[-1], data is not None, data

    def to_dict(self):
        return self._data


class Ref:
    """A path in the fake store: works as a collection or a document, like the Firestore calls we use."""

    def __init__(self, store, path):
        self.store, self.path = store, path

    def collection(self, name):
        return Ref(self.store, f'{self.path}/{name}')

    def document(self, name):
        return Ref(self.store, f'{self.path}/{name}')

    def get(self):
        return Snap(self.path, self.store.get(self.path))

    def set(self, doc, merge=False):
        old = self.store.get(self.path, {}) if merge else {}
        # Firestore's Increment sentinel: add to the stored number (0 when missing), as the server does.
        doc = {k: (old.get(k, 0) + v.value if type(v).__name__ == 'Increment' else v) for k, v in doc.items()}
        self.store[self.path] = {**old, **doc}

    def update(self, fields):
        if self.path not in self.store:
            raise KeyError(f'{self.path} not found')
        self.store[self.path] = {**self.store[self.path], **fields}

    def delete(self):
        self.store.pop(self.path, None)

    def stream(self):
        return [Snap(k, v) for k, v in self.store.items() if k.rsplit('/', 1)[0] == self.path]


class FakeDB:
    """Just enough of firestore.Client for todos, days and events. Docs live in a dict by path."""

    def __init__(self, docs=None):
        self.store = dict(docs or {})

    def collection(self, name):
        return Ref(self.store, name)


UID = 'thom'
OTHER = 'someone-else'


def done(name, sets, finished):
    """A finished workout logged with no plan: what history and names read."""
    return {'id': finished, 'name': 'w', 'status': 'done', 'finishedAt': finished, 'plan': [], 'diffs': [],
            'exercises': [], 'log': [{'exId': 'u-1', 'name': name, 'sets': sets}]}


class SchemaTest(unittest.TestCase):
    def test_accepts_planned_workout_and_a_stored_doc_with_a_tracker_log(self):
        self.assertEqual(wilo_data.validate(MINIMAL, 'plannedWorkout'), [])
        doc = {'id': 'w1', 'name': 'legs', 'status': 'in progress', 'plan': [], 'diffs': [], 'exercises': [],
               'log': TRACKER['exercises']}
        self.assertEqual(wilo_data.validate(doc), [])

    def test_accepts_blank_lbs_and_reps(self):
        doc = {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'lbs': '', 'reps': '', 'done': False}]}]}
        self.assertEqual(wilo_data.validate(doc, 'plannedWorkout'), [])

    def test_rejects_broken_workouts(self):
        broken = {
            'missing exercise name': {**MINIMAL, 'exercises': [{'sets': []}]},
            'set without reps': {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'done': False}]}]},
            'text weight': {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'lbs': 'heavy', 'reps': 8, 'done': False}]}]},
            'negative reps': {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'reps': -5, 'done': False}]}]},
            'done not boolean': {**MINIMAL, 'exercises': [{'name': 'x', 'sets': [{'reps': 8, 'done': 'yes'}]}]},
            'old nested shape': {'id': 'p', 'name': 'old', 'sessions': [{'blocks': []}]},
        }
        for label, doc in broken.items():
            with self.subTest(label):
                self.assertNotEqual(wilo_data.validate(doc, 'plannedWorkout'), [])

    def test_rejects_bad_ops(self):
        for op in [{'op': 'explode'}, {'op': 'remove'}, {'op': 'set', 'exId': 'x1', 'fields': {'log': []}},
                   {'op': 'move', 'exId': 'x1', 'to': -1}]:
            with self.subTest(op=op):
                self.assertNotEqual(wilo_data.validate(op, 'op'), [])

class DocIdTest(unittest.TestCase):
    def test_doc_id_is_tracker_style(self):
        self.assertRegex(wilo_data.doc_id({'name': 'Pull Press'}, NOW), r'^\d{2}-[a-z]{3}-\d{2}:\d{2}-pull-$')

LEGS = {'name': 'legs', 'assignedFor': '2026-10-08', 'exercises': [
    {'name': 'squat', 'cue': 'deep', 'sets': [{'lbs': 135, 'reps': 5, 'done': False}] * 3},
    {'name': 'leg curl', 'sets': [{'lbs': 50, 'reps': 10, 'done': False}] * 2},
    {'name': 'calf raise', 'sets': [{'reps': 15, 'done': False}] * 2}]}



class ViewTest(unittest.TestCase):
    """What the coach reads in a list (#143: every result is resent on each later call of a chat)."""

    def test_a_list_row_is_trimmed_and_keeps_exid_and_zero(self):
        w = {'name': 'a', 'status': 'planned', 'assignedFor': '2026-11-05', 'log': [], 'changes': 1,
             'exercises': [{'exId': 'x1', 'name': 'squat', 'cue': 'brace', 'instanceId': None,
                            'sets': [{'reps': 5, 'lbs': 0, 'done': False}]}]}
        row = wilo_data.view({'docId': 'a', **w})
        self.assertEqual(row, {'docId': 'a', 'name': 'a', 'status': 'planned', 'assignedFor': '2026-11-05', 'date': '2026-11-05',
                               'exercises': [{'exId': 'x1', 'name': 'squat', 'cue': 'brace', 'sets': [{'reps': 5, 'lbs': 0}]}],
                               'changes': 1})

    def test_a_done_row_has_the_log_but_not_the_plan(self):
        row = wilo_data.view({'docId': 'd', **done('bench', [{'reps': 5, 'lbs': 135, 'done': True}], '2026-11-01T00:00:00Z')})
        self.assertNotIn('exercises', row)
        self.assertEqual(row['log'], [{'exId': 'u-1', 'name': 'bench', 'sets': [{'reps': 5, 'lbs': 135, 'done': True}]}])

class MatchTest(unittest.TestCase):
    def test_cosmetic_differences_match(self):
        pairs = [('push up', 'Pushups '), ('push up', 'Push-ups'), ('seated calf raise', 'calf raise seated'),
                 ('leg raise', 'Leg raises….'), ('crane', 'crane-plane'), ('single leg curl', 'single leg curls seated ')]
        for q, name in pairs:
            with self.subTest(q=q, name=name):
                self.assertTrue(wilo_data.name_matches(q, name))

    def test_different_exercises_dont_match(self):
        for q, name in [('bench', 'Barbell curl'), ('squat', 'step up'), ('press', 'Pushups ')]:
            with self.subTest(q=q, name=name):
                self.assertFalse(wilo_data.name_matches(q, name))



def real_shape():
    """Shaped like the real docs (values made up): the log lists an exercise the user added first, so its order
    isn't the plan's; only the plan says the treadmill is timed; weights change set to set; blank and 0 weights;
    a custom column; a note."""
    plan = [{'exId': 'x1', 'name': 'Treadmill', 'timed': True, 'sets': [{'lbs': 0, 'reps': 300, 'done': False}]},
            {'exId': 'x2', 'name': 'Leg press', 'sets': [{'lbs': 90, 'reps': 10, 'done': False}] + [{'lbs': 200, 'reps': 10, 'done': False}] * 3},
            {'exId': 'x3', 'name': 'crane-plane', 'custom_name': 'Side',
             'sets': [{'lbs': 0, 'reps': 6, 'done': False, 'custom': 'R'}, {'lbs': 0, 'reps': 6, 'done': False, 'custom': 'L'}]}]
    log = [{'exId': 'u-a1', 'name': 'Calf raises ', 'timed': False, 'note': '', 'sets': [
                {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 60, 'reps': 10, 'done': True}, {'lbs': 50, 'reps': 10, 'done': False}]},
           {'exId': 'x1', 'name': 'Treadmill', 'timed': False, 'note': '', 'sets': [{'lbs': 0, 'reps': 300, 'done': False}]},
           {'exId': 'x2', 'name': 'Leg press', 'timed': False, 'note': 'knee ok', 'sets': [
                {'lbs': 90, 'reps': 10, 'done': True}, {'lbs': 180, 'reps': 10, 'done': True},
                {'lbs': 270, 'reps': 10, 'done': True}, {'lbs': 270, 'reps': 9, 'done': False}]},
           {'exId': 'x3', 'name': 'crane-plane', 'custom_name': 'Side', 'note': '', 'sets': [
                {'lbs': '', 'reps': 6, 'done': True, 'custom': 'R'}, {'lbs': '', 'reps': 6, 'done': False, 'custom': 'L'}]}]
    return plan, log



class TodoTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.later = NOW.replace(minute=30)

    def add(self, text, uid=UID, now=NOW, **kw):
        return wilo_data.add_todo(self.db, uid, text, now, **kw)

    def test_add_saves_immediately_under_own_uid(self):
        out = self.add('  buy milk ', due='2026-10-12 19:00')
        self.assertTrue(out['ok'])
        self.assertEqual(self.db.store[f"users/{UID}/todos/{out['docId']}"],
                         {'text': 'buy milk', 'done': False, 'createdAt': '2026-10-06T11:11:56.820Z', 'due': '2026-10-12 19:00'})

    def test_add_refuses_empty_text_and_duplicate_id(self):
        self.assertFalse(self.add('  ')['ok'])
        self.add('a')
        self.assertFalse(self.add('b')['ok'])  # same millisecond, same id: refuse, don't overwrite
        self.assertEqual(len(self.db.store), 1)

    def test_list_open_first_dated_before_undated(self):
        self.add('undated old', now=NOW)
        self.add('later', now=NOW + timedelta(seconds=1), due='2026-10-13')
        self.add('sooner', now=NOW + timedelta(seconds=2), due='2026-10-12 19:00')
        self.add('undated new', now=NOW + timedelta(seconds=3))
        finished = self.add('finished', now=NOW + timedelta(seconds=4), due='2026-10-01')['docId']
        wilo_data.update_todo(self.db, UID, finished, {'done': True}, self.later)
        self.assertEqual([t['text'] for t in wilo_data.todos(self.db, UID)], ['sooner', 'later', 'undated old', 'undated new'])
        self.assertEqual(wilo_data.todos(self.db, UID, include_done=True)[-1]['text'], 'finished')

    def test_update_checks_off_reopens_and_clears(self):
        tid = self.add('call mum', due='2026-10-12', notes='about Sunday')['docId']
        out = wilo_data.update_todo(self.db, UID, tid, {'done': True, 'notes': ''}, self.later)
        self.assertEqual(out['todo']['doneAt'], '2026-10-06T11:30:56.820Z')
        self.assertNotIn('notes', out['todo'])
        self.assertEqual(out['todo']['due'], '2026-10-12')  # None/absent leaves it as is
        out = wilo_data.update_todo(self.db, UID, tid, {'done': False}, self.later)
        self.assertNotIn('doneAt', out['todo'])

    def test_update_refuses_missing_unknown_field_and_empty_text(self):
        tid = self.add('x')['docId']
        self.assertFalse(wilo_data.update_todo(self.db, UID, 'nope', {'done': True}, NOW)['ok'])
        self.assertFalse(wilo_data.update_todo(self.db, UID, tid, {'priority': 1}, NOW)['ok'])
        self.assertFalse(wilo_data.update_todo(self.db, UID, tid, {'text': ' '}, NOW)['ok'])
        self.assertEqual(self.db.store[f'users/{UID}/todos/{tid}']['text'], 'x')

    def test_delete(self):
        tid = self.add('x')['docId']
        self.assertTrue(wilo_data.delete_todo(self.db, UID, tid)['ok'])
        self.assertEqual(self.db.store, {})
        self.assertFalse(wilo_data.delete_todo(self.db, UID, tid)['ok'])

    def test_users_only_touch_their_own_todos(self):
        tid = self.add('mine')['docId']
        self.assertEqual(wilo_data.todos(self.db, OTHER), [])
        self.assertFalse(wilo_data.update_todo(self.db, OTHER, tid, {'done': True}, NOW)['ok'])
        self.assertFalse(wilo_data.delete_todo(self.db, OTHER, tid)['ok'])
        self.assertFalse(self.db.store[f'users/{UID}/todos/{tid}']['done'])


class DayTest(unittest.TestCase):
    PAGE = {'date': '2026-11-11', 'grat': ['sleep'], 'wilos': ['train', 'email'], 'notes': [{'at': '08:42', 'text': 'flat'}],
            'score': {'Wilos:train': 'y'}, 'updatedAt': '2026-11-11T13:00:00.000Z'}

    def setUp(self):
        self.db = FakeDB({f'users/{UID}/days/2026-11-11': dict(self.PAGE), f'users/{UID}/days/2026-11-09': {'date': '2026-11-09'}})

    def test_get_day_and_a_missing_day(self):
        self.assertEqual(wilo_data.get_day(self.db, UID, '2026-11-11')['day']['wilos'], ['train', 'email'])
        out = wilo_data.get_day(self.db, UID, '2026-11-10')
        self.assertEqual((out['ok'], out['exists'], out['day']), (True, False, {}))
        self.assertFalse(wilo_data.get_day(self.db, UID, 'today')['ok'])

    def test_recent_days_newest_first_and_capped(self):
        self.assertEqual([d['date'] for d in wilo_data.recent_days(self.db, UID)], ['2026-11-11', '2026-11-09'])
        self.assertEqual(len(wilo_data.recent_days(self.db, UID, 1)), 1)

    def test_update_writes_retro_and_lists_but_never_notes_or_score(self):
        out = wilo_data.update_day(self.db, UID, '2026-11-11', {'retro': ' Good day. ', 'tomorrow': ['email first', ' '],
                                                                'wilos': None}, NOW)
        saved = self.db.store[f'users/{UID}/days/2026-11-11']
        self.assertEqual(saved['retro'], 'Good day.')
        self.assertEqual(saved['tomorrow'], ['email first'])
        self.assertEqual((saved['wilos'], saved['notes'], saved['score']), (self.PAGE['wilos'], self.PAGE['notes'], self.PAGE['score']))
        self.assertTrue(out['changes'])
        wilo_data.update_day(self.db, UID, '2026-11-11', {'retro': ''}, NOW)
        self.assertNotIn('retro', self.db.store[f'users/{UID}/days/2026-11-11'])

    def test_update_creates_a_day_and_rejects_bad_input(self):
        self.assertTrue(wilo_data.update_day(self.db, UID, '2026-11-12', {'wilos': ['plan']}, NOW)['ok'])
        self.assertEqual(self.db.store[f'users/{UID}/days/2026-11-12']['wilos'], ['plan'])
        self.assertFalse(wilo_data.update_day(self.db, UID, '2026-11-12', {'notes': []}, NOW)['ok'])
        self.assertFalse(wilo_data.update_day(self.db, UID, '2026-11-12', {'wilos': 'plan'}, NOW)['ok'])
        self.assertFalse(wilo_data.update_day(self.db, UID, 'tomorrow', {'retro': 'x'}, NOW)['ok'])

    def test_users_only_see_their_own_days(self):
        self.assertEqual(wilo_data.recent_days(self.db, OTHER), [])
        self.assertFalse(wilo_data.get_day(self.db, OTHER, '2026-11-11')['exists'])


class EventTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.n = 0

    def add(self, date, text, uid=UID, **kw):
        self.n += 1  # a new doc id each time
        return wilo_data.add_event(self.db, uid, date, text, NOW + timedelta(seconds=self.n), **kw)

    def test_add_saves_immediately_under_own_uid(self):
        out = self.add('2026-11-19', '  Dentist ', time='14:00', notes='bring the form')
        self.assertTrue(out['ok'])
        saved = self.db.store[f"users/{UID}/events/{out['docId']}"]
        self.assertEqual((saved['date'], saved['time'], saved['text'], saved['notes']),
                         ('2026-11-19', '14:00', 'Dentist', 'bring the form'))
        self.assertNotIn('time', self.add('2026-11-19', 'Mom visits')['event'])  # no time = all day

    def test_add_rejects_bad_dates_times_and_empty_text(self):
        for date, text, time in (('thursday', 'x', None), ('2026-02-30', 'x', None), ('2026-11-19', ' ', None),
                                 ('2026-11-19', 'x', '2pm'), ('2026-11-19', 'x', '24:00'), ('2026-11-19', 'x', '9:30')):
            with self.subTest(date=date, text=text, time=time):
                self.assertFalse(self.add(date, text, time=time)['ok'])
        self.assertEqual(self.db.store, {})

    def test_list_is_a_date_window_in_order(self):
        self.add('2026-11-20', 'late', time='18:00')
        self.add('2026-11-20', 'early', time='09:00')
        self.add('2026-11-20', 'all day')
        self.add('2026-11-16', 'monday')
        self.add('2026-11-23', 'next week')
        self.add('2026-11-15', 'last week')
        week = wilo_data.events(self.db, UID, '2026-11-16')
        self.assertEqual((week['start'], week['end']), ('2026-11-16', '2026-11-22'))
        self.assertEqual([e['text'] for e in week['events']], ['monday', 'all day', 'early', 'late'])
        self.assertEqual([e['text'] for e in wilo_data.events(self.db, UID, '2026-11-23', 1)['events']], ['next week'])
        self.assertEqual(wilo_data.events(self.db, UID, '2026-11-01', 999)['end'], '2027-01-01')  # capped at 62 days
        self.assertFalse(wilo_data.events(self.db, UID, 'today')['ok'])

    def test_update_moves_edits_and_clears(self):
        eid = self.add('2026-11-19', 'Dentist', time='14:00', notes='form')['docId']
        out = wilo_data.update_event(self.db, UID, eid, {'date': '2026-11-20', 'time': '', 'notes': None}, NOW)
        self.assertEqual((out['event']['date'], out['event']['notes']), ('2026-11-20', 'form'))
        self.assertNotIn('time', out['event'])
        self.assertTrue(out['changes'])
        for bad in ({'time': 'noon'}, {'date': ''}, {'text': ' '}, {'where': 'x'}):
            with self.subTest(bad=bad):
                self.assertFalse(wilo_data.update_event(self.db, UID, eid, bad, NOW)['ok'])
        self.assertFalse(wilo_data.update_event(self.db, UID, 'nope', {'text': 'x'}, NOW)['ok'])
        self.assertEqual(self.db.store[f'users/{UID}/events/{eid}']['text'], 'Dentist')

    def test_delete_and_users_only_touch_their_own(self):
        eid = self.add('2026-11-19', 'Dentist')['docId']
        self.assertEqual(wilo_data.events(self.db, OTHER, '2026-11-16')['events'], [])
        self.assertFalse(wilo_data.update_event(self.db, OTHER, eid, {'text': 'x'}, NOW)['ok'])
        self.assertFalse(wilo_data.delete_event(self.db, OTHER, eid)['ok'])
        self.assertTrue(wilo_data.delete_event(self.db, UID, eid)['ok'])
        self.assertFalse(wilo_data.delete_event(self.db, UID, eid)['ok'])



class RecordsTest(unittest.TestCase):
    """Personal records (#236). The shared cases also run against the tracker (tests/fe/records_test.mjs)."""

    def test_shared_cases(self):
        cases = json.loads((Path(__file__).parent / 'fixtures' / 'records_cases.json').read_text())['cases']
        for c in cases:
            with self.subTest(c['name']):
                records, prs = wilo_data.merge_records(c['records'], c['log'])
                self.assertEqual([[p['lbs'], p['reps']] for p in prs], c['prs'])
                for key, pts in c['front'].items():
                    self.assertEqual([[p['lbs'], p['reps']] for p in records[key]], pts)


class ConnectTest(unittest.TestCase):
    """With no key file (Cloud Run), connect() uses the environment's own identity instead of a JSON key."""

    def connect_with(self, key_exists):
        from unittest import mock
        import firebase_admin
        from firebase_admin import credentials
        with mock.patch.object(firebase_admin, '_apps', {}), \
             mock.patch.object(firebase_admin, 'initialize_app') as init, \
             mock.patch('os.path.exists', return_value=key_exists), \
             mock.patch.object(credentials, 'Certificate') as cert, \
             mock.patch.object(credentials, 'ApplicationDefault') as adc, \
             mock.patch('firebase_admin.firestore.client'):
            wilo_data.connect()
        return init.call_args, cert, adc

    def test_no_key_file_uses_application_default_credentials(self):
        init, cert, adc = self.connect_with(key_exists=False)
        adc.assert_called_once()
        cert.assert_not_called()
        self.assertIs(init.args[0], adc.return_value)
        self.assertEqual(init.args[1], {'projectId': wilo_data.CONFIG['project']})

    def test_key_file_is_used_when_present(self):
        init, cert, adc = self.connect_with(key_exists=True)
        cert.assert_called_once()
        adc.assert_not_called()


if __name__ == '__main__':
    unittest.main()
