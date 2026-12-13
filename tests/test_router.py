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
        for text in ('should I drop seated rows?', 'yes', 'I did 3 sets of curls at 25',
                     'drop seated rows. should I add a set to bench?'):
            self.assertIsNone(ops(text), text)
        self.assertEqual(len(ops('drop seated rows and add a set to bench')), 2, 'two changes, each a rule')
        self.assertEqual(ops('bench felt heavy. drop seated rows'), [{'op': 'remove', 'exId': 'x2'}], 'talk skipped')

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


class Parsing(unittest.TestCase):
    """Names, numbers and parts read by Python (#255, feat/255-parsing). Examples are made up, not logged messages."""

    def stub(self, **answer):
        base = {'intent': 'none', 'exercise': '', 'other': '', 'number': 0, 'day': ''}
        return lambda text, workout, today: {**base, **answer}

    def test_mentioned(self):
        self.assertTrue(router._mentioned('Bench press', 'change benchpress to 145'), 'run together')
        self.assertTrue(router._mentioned('Pushdowns', 'the push downs felt easy'), 'pulled apart')
        self.assertTrue(router._mentioned('One arm seated row', 'drop the seated rows'), 'only generic words')
        self.assertFalse(router._mentioned('Shoulder press', 'rest 30 seconds'), '"rest" is not "press"')
        self.assertFalse(router._mentioned('One arm incline raises', 'I did incline curls', every=True))
        self.assertTrue(router._mentioned('Face pulls', 'face pull at 30', every=True))

    def test_named(self):
        self.assertEqual(router.named('lose the meadows rose thing', W['exercises'])['exId'], 'x3')
        self.assertIsNone(router.named('lose the rows', W['exercises']), 'two rows')

    def test_jev_pick_not_named_python_reads_it(self):
        self.assertEqual(ops('id rather skip the face pull thing', self.stub(intent='remove', exercise='Bench press')),
                         [{'op': 'remove', 'exId': 'x4'}])

    def test_real_swap(self):
        w = {**W, 'exercises': [{'exId': 'd1', 'name': 'Dumbbell bench press', 'sets': 3}]}
        got = router.route('swap the dumbbell bench press for barbell bench press', w, TODAY)
        self.assertEqual(got['ops'][0]['exercise']['name'], 'Barbell bench press')
        self.assertIsNone(router.route('swap barbell curls for curls', W, TODAY), 'nothing new')

    def test_plausible_names(self):
        for bad in ('like si', 'all that in', 'movement and then I did the shrug', 'after deadlift', 'one'):
            self.assertFalse(router._plausible(bad), bad)
        for good in ('Hammer curls', 'One arm push-up airplane', 'Lean away laterals'):
            self.assertTrue(router._plausible(good), good)

    def test_add_between_and_scheme_first(self):
        add = self.stub(intent='add')
        got = ops('add lateral raises between the meadows rows and face pulls', add)
        self.assertEqual((got[0]['at'], got[0]['exercise']['name']), (3, 'Lateral raises'))
        got = ops('add 4x8 zercher squats with 95', add)
        self.assertEqual(got[0]['exercise']['name'], 'Zercher squats')
        self.assertEqual([(s['lbs'], s['reps']) for s in got[0]['exercise']['sets']], [(95, 8)] * 4)
        self.assertEqual(ops('can you add any hammer curls?', add)[0]['exercise']['name'], 'Hammer curls')
        self.assertIsNone(ops('add 3x10 after bench', add), 'no name')
        self.assertIsNone(ops('add face pull', add), 'already there')
        w = {**W, 'exercises': [{'exId': 'c1', 'name': 'Seated calf raise', 'sets': 3}]}
        self.assertEqual(router.route('add lateral raises', w, TODAY, add)['ops'][0]['op'], 'add',
                         'lateral raises are not the calf raise')

    def test_drop_one_set(self):
        got = ops('remove set 2 from bench press')
        self.assertEqual(got, [{'op': 'set', 'exId': 'x1', 'fields': {'sets': SETS[:2]}}])
        self.assertEqual(len(ops('delete the last set of face pulls')[0]['fields']['sets']), 1)
        self.assertIsNone(ops('remove step number four from bench press'), 'bench has 3 sets')
        self.assertIsNone(ops('remove step number four from bench press', self.stub(intent='remove',
                                                                                     exercise='Bench press')),
                          'a set, not the exercise')

    def test_move_to_where(self):
        self.assertEqual(ops('move curls to where the seated rows are'), [{'op': 'move', 'exId': 'x5', 'to': 1}])
        self.assertEqual(ops('get rid of the face pulls'), [{'op': 'remove', 'exId': 'x4'}])

    def test_parts(self):
        self.assertEqual(router.parts_of('can you remove the meadows rows and face pulls, please'),
                         ['can you remove the meadows rows', 'remove face pulls'])
        self.assertEqual(router.parts_of('drop curls. face pulls are fine'), ['drop curls', 'face pulls are fine'],
                         'a verb stays in its sentence')
        self.assertEqual(router.parts_of('drop curls and I did bench and rows'), ['drop curls', 'I did bench', 'rows'],
                         'talk in between stops the carry')

    def test_several(self):
        self.assertEqual(ops('remove the meadows rows and face pulls, please', self.stub()),
                         [{'op': 'remove', 'exId': 'x3'}, {'op': 'remove', 'exId': 'x4'}])
        self.assertEqual(ops('ok drop the curls. they hurt my elbow', self.stub()),
                         [{'op': 'remove', 'exId': 'x5'}], 'talk is skipped')
        self.assertIsNone(ops('drop the curls. or keep them, not sure', self.stub()), 'backed off')
        self.assertIsNone(ops('drop seated rows and add zercher squats to the end',
                              self.stub(intent='remove', exercise='Seated rows')),
                          'two changes, one fails: no guess at the whole')

    def test_reports_are_not_requests(self):
        self.assertIsNone(ops('I removed a set of face pulls cause they hurt',
                              self.stub(intent='drop_sets', exercise='Face pulls')))
        self.assertIsNone(ops('I did 3 sets of cable rows at 20', self.stub(intent='log', exercise='Meadows rows')),
                          'not the rows in the workout')

    def test_swap_pair(self):
        got = ops('drop face pulls and just do band pull aparts')
        self.assertEqual((got[0]['op'], got[0]['exId'], got[0]['exercise']['name']), ('replace', 'x4', 'Band pull aparts'))

    def test_custom_field(self):
        self.assertEqual(ops('add a custom field “grip” to bench press'),
                         [{'op': 'set', 'exId': 'x1', 'fields': {'custom_name': 'Grip'}}])
        got = ops('change bench to 145 and add a custom field for grip', self.stub())
        self.assertEqual([o['exId'] for o in got], ['x1', 'x1'])
        self.assertEqual(got[1]['fields'], {'custom_name': 'Grip'})


class JevParsing(Jev):
    """Jev's labels with Python reading the rest of the text."""

    def test_move_next_to_the_one_named(self):
        got = ops('can we have the bench go after face pulls', self.client(intent=('move_after', 0.9),
                                                                           exercise=('Bench press', 0.9),
                                                                           other=('Seated rows', 0.9)))
        self.assertEqual(got, [{'op': 'move', 'exId': 'x1', 'to': 3}])
        self.assertIsNone(ops('can we have the curls go after', self.client(intent=('move_after', 0.9),
                                                                             exercise=('Barbell curls', 0.9))))

    def test_day_from_the_text(self):
        self.assertEqual(ops('lets shift it all over to tomorrow', self.client(intent=('reschedule', 0.9),
                                                                               day=('Monday', 0.9))),
                         [{'op': 'workout', 'assignedFor': '2026-12-13'}])
        self.assertIsNone(ops('could the face pulls go to tomorrow', self.client(intent=('reschedule', 0.9))),
                          'one exercise, not the workout')
        self.assertIsNone(ops('for today move all', self.client(intent=('reschedule', 0.9), day=('Today', 0.9))))


if __name__ == '__main__':
    unittest.main()
