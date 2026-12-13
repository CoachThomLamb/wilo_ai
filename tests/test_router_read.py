"""Tests for wilo/router_read.py (#255): lookups answered from the data, no LLM. Made-up workouts in a fake store;
the classifier is a stub (no network).

    .venv/bin/python -m unittest discover -s tests -p test_router_read.py
"""
import json
import unittest
from datetime import date

from test_wilo_data import FakeDB
from wilo import router, router_read

TODAY = date(2026, 12, 12)   # a Saturday
UID = 'u1'
W = {'docId': 'd1', 'name': 'Upper', 'assignedFor': '2026-12-12', 'exercises': [
    {'exId': 'x1', 'name': 'Bench press', 'sets': 3},
    {'exId': 'x2', 'name': 'Step ups', 'sets': 3},
]}


def stub(intent, exercise=''):
    return lambda text, workout, today: {'intent': intent, 'exercise': exercise, 'other': '', 'number': 0, 'day': ''}


def read(text, intent, workout=W, exercise=''):
    p = router.route(text, workout, TODAY, stub(intent, exercise))
    return p and p.get('read')


def s(reps, lbs='', done=True, **kw):
    return {'reps': reps, 'lbs': lbs, 'done': done, **kw}


def store():
    base = f'users/{UID}/workouts'
    return FakeDB({
        f'{base}/a': {'name': 'Legs', 'status': 'done', 'assignedFor': '2026-12-08',
                      'finishedAt': '2026-12-08T23:10:00.000Z', 'exercises': [], 'log': [
                          {'exId': 'x1', 'name': 'Step ups', 'custom_name': 'Risers',
                           'sets': [s(8, 30, custom='3'), s(8, 30, custom='4')]},
                          {'exId': 'x2', 'name': 'Calf raise', 'sets': [s(12, 45, done=False)]}]},
        f'{base}/b': {'name': 'Upper', 'status': 'done', 'assignedFor': '2026-12-10',
                      'finishedAt': '2026-12-11T02:30:00.000Z', 'exercises': [], 'log': [
                          {'exId': 'x1', 'name': 'Bench press', 'sets': [s(5, 185), s(5, 185), s(4, 185)],
                           'note': 'felt fast'}]},
        f'{base}/c': {'name': 'Upper', 'status': 'done', 'assignedFor': '2026-12-03',
                      'finishedAt': '2026-12-03T23:00:00.000Z', 'exercises': [], 'log': [
                          {'exId': 'x1', 'name': 'Bench press', 'sets': [s(5, 175), s(5, 175)]}]},
        f'{base}/d': {'name': 'Pull', 'status': 'planned', 'assignedFor': '2026-12-14', 'log': [], 'exercises': [
            {'exId': 'x1', 'name': 'Deadlift', 'sets': [s(5, 225, False), s(5, 225, False)]},
            {'exId': 'x2', 'name': 'Chin ups', 'sets': [s(8, done=False)] * 3}]},
    })


class Propose(unittest.TestCase):
    def test_exercise(self):
        self.assertEqual(read('what did i do on bench last time?', 'lookup', exercise='Bench press'),
                         {'tool': 'exercise_history', 'name': 'Bench press'})
        self.assertEqual(read('last time I did lunges how much weight did I use?', 'lookup'),
                         {'tool': 'exercise_history', 'name': 'lunges'}, 'not in the workout: the typed name')

    def test_last_workout(self):
        self.assertEqual(read('I hit finish, did it save?', 'last_workout'), {'tool': 'last_workout'})
        self.assertEqual(read('can you check my last completed workout', 'last_workout'), {'tool': 'last_workout'})
        self.assertIsNone(read('Save it', 'last_workout'), 'not a question')
        self.assertIsNone(read('Show it to me again?', 'last_workout'), 'not about the last one')

    def test_day(self):
        self.assertEqual(read("what's my workout today?", 'day_workout'), {'tool': 'day_workout', 'date': '2026-12-12'})
        self.assertEqual(read('what am I doing tomorrow?', 'day_workout'), {'tool': 'day_workout', 'date': '2026-12-13'})
        self.assertEqual(read('what am I doing monday?', 'day_workout'), {'tool': 'day_workout', 'date': '2026-12-14'})
        self.assertEqual(read('what did I do on wednesday?', 'day_workout'),
                         {'tool': 'day_workout', 'date': '2026-12-09'}, 'past tense: the last one')
        self.assertIsNone(read('today is tuesday', 'day_workout'), 'not a question')
        self.assertIsNone(read('what did I do last week?', 'day_workout'), 'a week, not a day')
        self.assertIsNone(read('what am I doing today or tomorrow?', 'day_workout'), 'two days')

    def test_count(self):
        self.assertEqual(read('how many workouts have I done so far', 'workout_count'), {'tool': 'workout_count'})
        self.assertIsNone(read('how many sets of bench?', 'workout_count'))

    def test_judgement_and_changes_stay_with_claude(self):
        for text in ('are you sure about 15 lbs? what did I do last time?', 'should I increase bench from last time?',
                     'why is bench only 135, what did I do last week?', 'what am I doing today? load it please',
                     'plan today', 'what are we increasing today?'):
            for kind in router_read.KINDS:
                with self.subTest(text=text, kind=kind):
                    self.assertIsNone(read(text, kind, exercise='Bench press'))

    def test_no_workout_on_screen(self):
        self.assertEqual(read("what's my workout today?", 'day_workout', workout=None),
                         {'tool': 'day_workout', 'date': '2026-12-12'})
        self.assertIsNone(router.route('drop bench', None, TODAY, stub('remove', 'Bench press')), 'only lookups')
        self.assertIsNone(router.route('add curls', {'exercises': []}, TODAY, stub('add')), 'only lookups')

    def test_jev_without_a_workout_asks_no_exercise(self):
        import httpx
        sent = []

        def answer(request):
            sent.append(json.loads(request.content))
            choice = lambda c: {'type': 'choice', 'choice': c, 'confidence': 0.9, 'probabilities': {}}
            return httpx.Response(200, json={'usage': {}, 'answers': {'intent': choice('day_workout'),
                                                                      'day': choice('Tomorrow')}})
        jev = router.jev_classifier('k', httpx.Client(transport=httpx.MockTransport(answer)))
        p = router.route('whats on for tomorrow?', None, TODAY, jev)
        self.assertEqual(p['read'], {'tool': 'day_workout', 'date': '2026-12-13'})
        self.assertNotIn('exercise', sent[0]['questions'])
        self.assertIn('workout_count', sent[0]['questions']['intent']['criteria'])


class Reply(unittest.TestCase):
    def reply(self, r):
        return router_read.reply(r, store(), UID, TODAY)

    def test_history(self):
        self.assertEqual(self.reply({'tool': 'exercise_history', 'name': 'bench'}),
                         'Bench press, last time Thu Dec 10 (Upper): 2×5@185 4@185 (note: felt fast)\n'
                         'Before that, Thu Dec 3 (Upper): 2×5@175')
        self.assertEqual(self.reply({'tool': 'exercise_history', 'name': 'step up'}),
                         'Step ups, last time Tue Dec 8 (Legs): 8@30 [Risers 3] 8@30 [Risers 4]')
        self.assertIsNone(self.reply({'tool': 'exercise_history', 'name': 'squat'}), 'nothing logged: Claude')

    def test_last_workout(self):
        self.assertEqual(self.reply({'tool': 'last_workout'}),
                         'Upper, Thu Dec 10: saved as done at 9:30 pm, 3 sets logged.\n'
                         'Bench press 2×5@185 4@185 (note: felt fast)')

    def test_day(self):
        self.assertEqual(self.reply({'tool': 'day_workout', 'date': '2026-12-14'}),
                         'Monday Dec 14: Pull\n- Deadlift 2×5@225\n- Chin ups 3×8')
        self.assertEqual(self.reply({'tool': 'day_workout', 'date': '2026-12-08'}),
                         'Tuesday Dec 8: Legs (done)\n- Step ups 8@30 [Risers 3] 8@30 [Risers 4]\n- Not done: Calf raise')
        self.assertEqual(self.reply({'tool': 'day_workout', 'date': '2026-12-11'}), 'Nothing logged for yesterday.')
        self.assertEqual(self.reply({'tool': 'day_workout', 'date': '2026-12-12'}),
                         'Nothing planned for today. Next planned: Pull, Mon Dec 14.')
        self.assertEqual(self.reply({'tool': 'day_workout', 'date': '2026-12-13'}),
                         'Nothing planned for tomorrow. Next planned: Pull, Mon Dec 14.')

    def test_count(self):
        self.assertEqual(self.reply({'tool': 'workout_count'}),
                         "You've finished 3 workouts since Thu Dec 3, 3 in the last 4 weeks. The last one: Thu Dec 10.")


if __name__ == '__main__':
    unittest.main()
