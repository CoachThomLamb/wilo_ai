"""Tests for wilo/router.py (#255): the rules, name matching, and the classifier's answers checked like a rule's.
No network: the classifier is a stub.

    .venv/bin/python -m unittest tests.test_router
"""
import json
import unittest
from datetime import date

from wilo import router

TODAY = date(2026, 12, 12)   # a Saturday
SETS = [{'lbs': 135, 'reps': 5}, {'lbs': 135, 'reps': 5}, {'lbs': 135, 'reps': 5}]
W = {'docId': 'd1', 'name': 'Upper', 'assignedFor': '2026-12-12', 'exercises': [
    {'exId': 'x1', 'name': 'Bench press', 'sets': SETS},
    {'exId': 'x2', 'name': 'Seated rows', 'sets': 3},
    {'exId': 'x3', 'name': 'Meadows rows', 'sets': 3},
    {'exId': 'x4', 'name': 'Face pulls', 'sets': [{'lbs': 30, 'reps': 15}] * 2},
    {'exId': 'x5', 'name': 'Barbell curls', 'sets': 3},
]}


def ops(text, classify=None):
    p = router.route(text, W, TODAY, classify)
    return p and p['ops']


class Rules(unittest.TestCase):
    def test_remove(self):
        self.assertEqual(ops('Drop seated rows.'), [{'op': 'remove', 'exId': 'x2'}])
        self.assertEqual(ops('take the face pulls out please'), [{'op': 'remove', 'exId': 'x4'}])

    def test_weight(self):
        got = ops('change bench weight to 145')
        self.assertEqual([s['lbs'] for s in got[0]['fields']['sets']], [145, 145, 145])
        self.assertEqual([s['reps'] for s in got[0]['fields']['sets']], [5, 5, 5], 'reps stay')
        self.assertEqual(ops('face pulls at 35 lbs')[0]['fields']['sets'][0], {'lbs': 35, 'reps': 15})

    def test_sets(self):
        self.assertEqual(len(ops('add a set to face pulls')[0]['fields']['sets']), 3)
        self.assertEqual(len(ops('add two sets to bench')[0]['fields']['sets']), 5)
        self.assertEqual(len(ops('drop a set from bench press')[0]['fields']['sets']), 2)

    def test_replace(self):
        got = ops('swap barbell curls for hammer curls')
        self.assertEqual(got[0]['op'], 'replace')
        self.assertEqual(got[0]['exercise']['name'], 'Hammer curls')
        self.assertIsNone(ops('change bench to 12 reps each'), 'not a new exercise: the coach')

    def test_move(self):
        self.assertEqual(ops('move face pulls after seated rows'), [{'op': 'move', 'exId': 'x4', 'to': 2}])
        self.assertEqual(ops('put curls first'), [{'op': 'move', 'exId': 'x5', 'to': 0}])
        self.assertIsNone(ops('move bench first'), 'already first')

    def test_reschedule(self):
        self.assertEqual(ops('move this workout to monday'), [{'op': 'workout', 'assignedFor': '2026-12-14'}])
        self.assertEqual(ops('push it to tomorrow'), [{'op': 'workout', 'assignedFor': '2026-12-13'}])

    def test_names(self):
        self.assertIsNone(ops('drop rows'), 'two exercises are rows: ask, not guess')
        self.assertIsNone(ops('drop squats'), 'not in the workout')
        self.assertIsNone(ops('remove step four from bench press'), 'more words than the name')
        self.assertEqual(ops('drop meadow row'), [{'op': 'remove', 'exId': 'x3'}])

    def test_to_claude(self):
        for text in ('drop seated rows and add a set to bench', 'should I drop seated rows?', 'yes',
                     'I did 3 sets of curls at 25', 'bench felt heavy. drop seated rows'):
            self.assertIsNone(ops(text), text)

    def test_say(self):
        self.assertEqual(router.route('drop seated rows', W, TODAY)['say'], 'Drop Seated rows?')


class Classifier(unittest.TestCase):
    def stub(self, **answer):
        base = {'intent': 'none', 'exercise': '', 'other': '', 'number': 0, 'day': ''}
        return lambda text, workout, today: {**base, **answer}

    def test_rules_first(self):
        def boom(*a):
            raise AssertionError('classifier called')
        self.assertEqual(ops('drop seated rows', boom), [{'op': 'remove', 'exId': 'x2'}])

    def test_answer_is_checked(self):
        self.assertEqual(ops('lose the meadows rose', self.stub(intent='remove', exercise='Meadows rows')),
                         [{'op': 'remove', 'exId': 'x3'}])
        self.assertIsNone(ops('lose the squats', self.stub(intent='remove', exercise='Squats')), 'not listed')
        self.assertIsNone(ops('whatever', self.stub(intent='weight', exercise='Bench press', number=0)))
        self.assertIsNone(ops('next month', self.stub(intent='reschedule', day='2027-02-01')), 'too far out')

    def test_failure_goes_to_claude(self):
        def down(*a):
            raise RuntimeError('API down')
        self.assertIsNone(ops('id rather skip the meadows rose thing', down))

    def test_rule_name(self):
        p = router.route('ditch the meadow rose thing', W, TODAY,
                         self.stub(intent='remove', exercise='Meadows rows'))
        self.assertEqual(p['rule'], 'classifier:remove')


if __name__ == '__main__':
    unittest.main()


class Jev(unittest.TestCase):
    """jev_classifier against a stand-in for TypeSafe's API (no network)."""

    def client(self, one=0.9, intent=('remove', 0.9), exercise=('Meadows rows', 0.9), other=('Bench press', 0.9),
               day=('Monday', 0.9)):
        import httpx
        self.sent = []

        def answer(request):
            self.sent.append(json.loads(request.content))
            choice = lambda c: {'type': 'choice', 'choice': c[0], 'confidence': c[1], 'probabilities': {}}
            return httpx.Response(200, json={'model': 'jev-1.14.0', 'usage': {'input_tokens': 300},
                                             'answers': {'one_change': {'type': 'noul', 'noul': one},
                                                         'intent': choice(intent), 'exercise': choice(exercise),
                                                         'other': choice(other), 'day': choice(day)}})
        return router.jev_classifier('test-key', httpx.Client(transport=httpx.MockTransport(answer)))

    def test_remove(self):
        self.assertEqual(ops('id rather skip the meadows rose thing', self.client()), [{'op': 'remove', 'exId': 'x3'}])
        q = self.sent[0]
        self.assertEqual(q['model'], 'jev-1.14.0')
        self.assertIn('Meadows rows', q['questions']['exercise']['criteria'])
        self.assertEqual(q['state']['message'], 'id rather skip the meadows rose thing')

    def test_unsure_goes_to_claude(self):
        self.assertIsNone(ops('id rather skip the meadows rose thing', self.client(intent=('remove', 0.2))))
        self.assertIsNone(ops('id rather skip the rows thing', self.client(exercise=('Meadows rows', 0.2))), 'two rows')
        self.assertIsNone(ops('id rather skip the meadows rose thing', self.client(intent=('other', 0.9))))

    def test_unsure_exercise_read_from_the_text(self):
        self.assertEqual(ops('id rather skip the meadows rose thing', self.client(exercise=('Meadows rows', 0.2))),
                         [{'op': 'remove', 'exId': 'x3'}])
        self.assertEqual(ops('id rather skip the meadows rose thing', self.client(exercise=('Bench press', 0.9))),
                         [{'op': 'remove', 'exId': 'x3'}], "Jev's pick isn't in the text: Python's is")

    def test_exercise_must_be_named(self):
        self.assertIsNone(ops('drop the bonus one', self.client(exercise=('Face pulls', 0.9))))

    def test_add(self):
        got = ops('add shoulder press 3x10 with 15,17.5,17.5 after seated rows',
                  self.client(intent=('add', 0.9)))
        self.assertEqual(got[0]['op'], 'add')
        self.assertEqual(got[0]['at'], 2)
        self.assertEqual(got[0]['exercise']['name'], 'Shoulder press')
        self.assertEqual([(s['lbs'], s['reps']) for s in got[0]['exercise']['sets']], [(15, 10), (17.5, 10), (17.5, 10)])

    def test_scheme(self):
        got = ops('change bench to 12 reps each', self.client(intent=('scheme', 0.9), exercise=('Bench press', 0.9)))
        self.assertEqual([(s['lbs'], s['reps']) for s in got[0]['fields']['sets']], [(135, 12)] * 3)

    def test_log(self):
        got = ops('i did 2 sets of face pulls at 35 for 15', self.client(intent=('log', 0.9),
                                                                         exercise=('Face pulls', 0.9)))
        self.assertEqual([s.get('done') for s in got[0]['fields']['sets']], [True, True])

    def test_lookup(self):
        p = router.route('what did i do on bench last time', W, TODAY,
                         self.client(intent=('lookup', 0.9), exercise=('Bench press', 0.9)))
        self.assertEqual(p['read'], {'tool': 'exercise_history', 'name': 'Bench press'})

    def test_several(self):
        self.assertEqual(ops('drop seated rows and face pulls', self.client(intent=('other', 0.9))),
                         [{'op': 'remove', 'exId': 'x2'}, {'op': 'remove', 'exId': 'x4'}])

    def test_numbers_from_the_text(self):
        got = ops('bump up the bench presses to 155 lbs ok', self.client(intent=('weight', 0.9),
                                                                         exercise=('Bench press', 0.9)))
        self.assertEqual({s['lbs'] for s in got[0]['fields']['sets']}, {155})
        self.assertIsNone(ops('bench 135 then 155 ok', self.client(intent=('weight', 0.9),
                                                                   exercise=('Bench press', 0.9))))

    def test_swap_name_from_the_text(self):
        got = ops('could we do the curls with hammer curls', self.client(intent=('replace', 0.9),
                                                                         exercise=('Barbell curls', 0.9)))
        self.assertEqual(got[0]['exercise']['name'], 'Hammer curls')

    def test_only_n_sets_is_a_total(self):
        got = ops('only 2 sets of bench today', self.client(intent=('drop_sets', 0.9), exercise=('Bench press', 0.9)))
        self.assertEqual(len(got[0]['fields']['sets']), 2)
        self.assertIsNone(ops('just 3 sets of bench', self.client(intent=('drop_sets', 0.9),
                                                                  exercise=('Bench press', 0.9))), 'already 3')

    def test_reschedule(self):
        self.assertEqual(ops('lets shift it all over to monday', self.client(intent=('reschedule', 0.9))),
                         [{'op': 'workout', 'assignedFor': '2026-12-14'}])

    def test_api_error_goes_to_claude(self):
        import httpx
        down = router.jev_classifier('k', httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(529, json={'detail': 'overloaded'}))))
        self.assertIsNone(ops('id rather skip the meadows rose thing', down))


class Referee(unittest.TestCase):
    def test_haiku_picks_or_passes(self):
        jev = Jev()
        jev.setUp = None
        classify = jev.client(intent=('remove', 0.5), exercise=('Meadows rows', 0.5))
        picked = router.route_refereed('id rather skip the meadows rose thing', W, TODAY, classify, lambda t, w, chips: chips[0])
        self.assertEqual(picked['ops'], [{'op': 'remove', 'exId': 'x3'}])
        self.assertTrue(picked['rule'].endswith('+haiku'))
        self.assertIsNone(router.route_refereed('id rather skip the meadows rose thing', W, TODAY, classify, lambda *a: None))
