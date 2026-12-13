"""A tap runs the tool (#254): wilo/chips.py on its own, then POST /chat and /chat/apply over HTTP in-process (fake
Firestore, stubbed token check, scripted Claude; see test_chat.py). Postgres traces rows: test_tracker_pg.py.

    .venv/bin/python -m unittest tests.test_chips
"""

import json
import os
import unittest

import test_chat
from test_chat import ME, message, text, tool_use
from test_wilo_data import LEGS, NOW

from wilo import chat, chips
from wilo import data as wilo_data

DRY = {'ok': True, 'dryRun': True, 'path': 'users/u/workouts/d', 'exercises': []}


def turn(*steps):
    """[(tool name, args, result dict, is_error)] → a turn's messages, one tool call per model call."""
    out = [{'role': 'user', 'content': 'x'}]
    for i, (name, args, result, failed) in enumerate(steps):
        out.append({'role': 'assistant', 'content': [tool_use(name, args, id=f't{i}')]})
        out.append({'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': f't{i}',
                                                 'content': json.dumps(result), 'is_error': failed}]})
    out.append({'role': 'assistant', 'content': [text('Drop calf raises?')]})
    return out


class OfferTest(unittest.TestCase):
    OPS = {'doc_id': 'd', 'ops': [{'op': 'remove', 'exId': 'x3'}]}

    def test_a_turn_that_ends_on_a_dry_run_offers_it(self):
        chip = chips.offer(turn(('exercise_history', {'name': 'calf'}, {'history': []}, False),
                                ('change_workout', self.OPS, DRY, False),
                                ('exercise_names', {}, {'names': []}, False)))   # reads after it don't matter
        self.assertEqual(chip, {'tool': 'change_workout', 'args': self.OPS, 'say': 'Yes, save it',
                                'rule': 'offer:change_workout'})

    def test_no_offer_after_a_write_a_failure_or_no_dry_run(self):
        self.assertIsNone(chips.offer(turn(('change_workout', self.OPS, DRY, False),
                                           ('change_workout', {**self.OPS, 'write': True}, {'ok': True}, False))))
        self.assertIsNone(chips.offer(turn(('change_workout', self.OPS, {'ok': False, 'errors': ['x']}, False))))
        self.assertIsNone(chips.offer(turn(('change_workout', self.OPS, DRY, True))))
        self.assertIsNone(chips.offer(turn(('exercise_history', {'name': 'calf'}, {'history': []}, False))))
        self.assertIsNone(chips.offer([{'role': 'user', 'content': 'hi'}, {'role': 'assistant', 'content': [text('Hi')]}]))

    def test_the_last_dry_run_is_the_offer(self):
        assign = {'workout': {'name': 'legs', 'exercises': []}}
        chip = chips.offer(turn(('change_workout', self.OPS, DRY, False), ('assign_workout', assign, DRY, False)))
        self.assertEqual((chip['tool'], chip['args']), ('assign_workout', assign))

    def test_router_proposal_and_clean(self):
        prop = {'ops': [{'op': 'remove', 'exId': 'x3'}], 'say': 'Drop calf raise?', 'rule': 'remove'}
        chip = chips.from_proposal(prop, 'd')
        self.assertEqual(chip, {'tool': 'change_workout', 'args': self.OPS, 'say': 'Drop calf raise?', 'rule': 'remove'})
        self.assertIsNone(chips.from_proposal({'ops': [], 'read': {'tool': 'exercise_history'}, 'say': 'x'}, 'd'))
        self.assertEqual(chips.clean({**chip, 'args': {**self.OPS, 'write': False}}),
                         ('change_workout', self.OPS, 'Drop calf raise?', 'remove'))
        for bad in (None, {}, {**chip, 'tool': 'add_todo'}, {**chip, 'args': []}, {**chip, 'say': ''},
                    {**chip, 'say': 'x' * 201}, {**chip, 'args': {'ops': ['x' * chips.MAX_ARGS]}}):
            self.assertIsNone(chips.clean(bad), bad)

    def test_done_text(self):
        self.assertEqual(chips.done_text('Drop calf raise?', True), 'Done: Drop calf raise.')
        self.assertEqual(chips.done_text('Yes, save it', True), 'Saved.')
        self.assertIn("didn't save", chips.done_text('Yes', False))


class TapTest(unittest.TestCase):
    """POST /chat's chips and POST /chat/apply on the fake Firestore (test_chat.ChatTest's setup, not its tests)."""
    claude, post = test_chat.ChatTest.claude, test_chat.ChatTest.post

    def setUp(self):
        test_chat.ChatTest.setUp(self)
        self.doc = wilo_data.assign(self.db, ME, LEGS, True, NOW)['docId']
        self.ops = [{'op': 'remove', 'exId': 'x3'}]
        self.saved_router = os.environ.pop('WILO_ROUTER', None)

    def tearDown(self):
        os.environ.pop('WILO_ROUTER', None)
        if self.saved_router is not None:
            os.environ['WILO_ROUTER'] = self.saved_router
        test_chat.ChatTest.tearDown(self)

    def names(self):
        return [e['name'] for e in self.db.store[f'users/{ME}/workouts/{self.doc}']['exercises']]

    def apply(self, body, token='my-token'):
        return self.http.post('/chat/apply', json=body, headers={'Authorization': f'Bearer {token}'})

    def offer(self, *more):
        """Claude dry-runs dropping calf raises, then asks: the reply carries the chip."""
        self.claude(message('tool_use', tool_use('change_workout', {'doc_id': self.doc, 'ops': self.ops}, id='d1')),
                    *(more or [message('end_turn', text('Drop calf raises?'))]))
        return self.post({'message': 'calves are fried'}).json()

    def test_write_tools_say_what_a_dry_run_does_in_the_chat(self):
        self.claude(message('end_turn', text('Hi.')))
        self.post({'message': 'hi'})
        tools = {t['name']: t['description'] for t in chat._client.requests[0]['tools']}
        self.assertTrue(tools['change_workout'].endswith(chips.NOTE))
        self.assertNotIn(chips.NOTE, tools['exercise_history'])

    def test_a_dry_run_offer_is_a_chip_and_the_tap_saves_it_without_claude(self):
        r = self.offer()
        self.assertEqual(r['chip'], {'tool': 'change_workout', 'args': {'doc_id': self.doc, 'ops': self.ops},
                                     'say': 'Yes, save it', 'rule': 'offer:change_workout'})
        self.assertEqual(self.names(), ['squat', 'leg curl', 'calf raise'], 'a dry run saves nothing')
        fake = self.claude()   # no responses: any model call would fail
        tap = self.apply({'chatId': r['chatId'], 'chip': r['chip'], 'message': 'Yes, save it'})
        self.assertEqual(tap.status_code, 200, tap.text)
        self.assertEqual(tap.json(), {'chatId': r['chatId'], 'reply': 'Saved.', 'ok': True, 'tools': ['change_workout']})
        self.assertEqual(fake.requests, [])
        self.assertEqual(self.names(), ['squat', 'leg curl'])
        # Claude's next turn sees what the tap saved, as a tracker note, and Wilo's reply.
        nxt = self.claude(message('end_turn', text('Nice.')))
        self.post({'message': 'thanks', 'chatId': r['chatId']})
        msgs = nxt.requests[0]['messages']
        self.assertTrue(msgs[-3]['content'].startswith('Yes, save it\n[Tracker app, not typed by the user: '))
        self.assertIn('"write": true', msgs[-3]['content'])
        self.assertEqual(msgs[-2], {'role': 'assistant', 'content': [text('Saved.')]})
        self.assertEqual(msgs[-1], {'role': 'user', 'content': 'thanks'})

    def test_with_offer_choices_the_tap_carries_the_owed_result(self):
        r = self.offer(message('tool_use', text('Drop calf raises?'),
                               tool_use(chat.CHOICES, {'options': ['Yes', 'No']}, id='c1')))
        self.assertEqual((r['choices'], r['chip']['tool']), (['Yes', 'No'], 'change_workout'))
        self.assertTrue(self.apply({'chatId': r['chatId'], 'chip': r['chip'], 'message': 'Yes'}).json()['ok'])
        nxt = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'next?', 'chatId': r['chatId']})
        user = nxt.requests[0]['messages'][-3]['content']
        self.assertEqual(user[0], {'type': 'tool_result', 'tool_use_id': 'c1', 'content': chat.CHOICES_SHOWN})
        self.assertTrue(user[1]['text'].startswith('Yes\n[Tracker app'))

    def test_no_chip_when_claude_saved_it(self):
        self.claude(message('tool_use', tool_use('change_workout', {'doc_id': self.doc, 'ops': self.ops, 'write': True})),
                    message('end_turn', text('Dropped.')))
        self.assertNotIn('chip', self.post({'message': 'drop calves'}).json())

    def test_a_tap_that_fails_saves_nothing_and_says_so(self):
        r = self.offer()
        self.db.store[f'users/{ME}/workouts/{self.doc}']['status'] = 'done'   # finished in the meantime
        tap = self.apply({'chatId': r['chatId'], 'chip': r['chip']}).json()
        self.assertFalse(tap['ok'])
        self.assertIn("didn't save", tap['reply'])
        nxt = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'hm', 'chatId': r['chatId']})
        msgs = nxt.requests[0]['messages']
        self.assertEqual(len(msgs), 5, 'the offer turn (4) and the new message: the failed tap is not in the chat')
        self.assertNotIn('Tracker app', json.dumps(msgs))

    def test_apply_shorthand_and_refusals(self):
        r = self.apply({'docId': self.doc, 'ops': self.ops, 'say': 'Drop calf raise?'})
        self.assertEqual((r.status_code, r.json()['reply']), (200, 'Done: Drop calf raise.'))
        self.assertEqual(self.names(), ['squat', 'leg curl'])
        self.assertEqual(self.apply({'docId': self.doc, 'ops': self.ops}, token='nope').status_code, 401)
        self.assertEqual(self.apply({'docId': self.doc, 'ops': self.ops}, token='other-token').status_code, 403)
        self.assertEqual(self.apply({'chip': {'tool': 'add_todo', 'args': {}, 'say': 'x'}}).status_code, 400)
        self.assertEqual(self.apply({'chatId': 'nope', 'docId': self.doc, 'ops': self.ops}).status_code, 404)

    def test_someone_elses_workout_is_not_found_by_a_tap(self):
        r = self.apply({'docId': self.doc, 'ops': self.ops}, token='my-token')
        self.assertTrue(r.json()['ok'])
        chat.allowed_uids = lambda: {ME, 'someone-else'}
        other = self.apply({'docId': self.doc, 'ops': [{'op': 'remove', 'exId': 'x1'}]}, token='other-token').json()
        self.assertFalse(other['ok'])   # the tool runs as the token's user: their workouts only
        self.assertEqual(self.names(), ['squat', 'leg curl'])

    # ---- the router in front of Claude (WILO_ROUTER) ----

    def screen(self):
        return {'docId': self.doc, 'name': 'legs', 'exercises': 3, 'sets': 7, 'done': 0,
                'at': {'index': 1, 'name': 'squat', 'set': 1, 'sets': 3}}

    def test_router_is_off_by_default(self):
        fake = self.claude(message('end_turn', text('Sure.')))
        r = self.post({'message': 'drop calf raise', 'screen': self.screen()}).json()
        self.assertEqual((len(fake.requests), r['reply']), (1, 'Sure.'))

    def test_router_answers_a_clear_change_without_claude(self):
        os.environ['WILO_ROUTER'] = 'rules'
        fake = self.claude()
        r = self.post({'message': 'drop calf raise', 'screen': self.screen()}).json()
        self.assertEqual(fake.requests, [])
        self.assertEqual(r['reply'], 'Drop calf raise?')
        self.assertTrue(r['ask'])
        self.assertEqual(r['chip'], {'tool': 'change_workout', 'args': {'doc_id': self.doc, 'ops': self.ops},
                                     'say': 'Drop calf raise?', 'rule': 'remove'})
        tap = self.apply({'chatId': r['chatId'], 'chip': r['chip'], 'message': 'drop calf raise',
                          'screen': self.screen()}).json()
        self.assertEqual(tap['reply'], 'Done: Drop calf raise.')
        self.assertEqual(self.names(), ['squat', 'leg curl'])
        # Claude later sees the typed message with the screen line, and that the app saved it.
        nxt = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'thanks', 'chatId': r['chatId']})
        first = nxt.requests[0]['messages'][0]['content']
        self.assertTrue(first.startswith('[Tracker app, not typed by the user: workout "legs"'))
        self.assertIn('\ndrop calf raise\n[Tracker app, not typed by the user: the app showed', first)

    def test_ask_wilo_skips_the_router(self):
        os.environ['WILO_ROUTER'] = 'rules'
        fake = self.claude(message('end_turn', text('Why drop them?')))
        r = self.post({'message': 'drop calf raise', 'screen': self.screen(), 'ask': True}).json()
        self.assertEqual((len(fake.requests), r['reply']), (1, 'Why drop them?'))

    def test_router_passes_what_it_is_not_sure_of(self):
        os.environ['WILO_ROUTER'] = 'rules'
        for msg, screen in (('how heavy should squats be?', self.screen()), ('drop calf raise', None),
                            ('drop calf raise', {**self.screen(), 'docId': 'nope'}), ('drop bench', self.screen())):
            fake = self.claude(message('end_turn', text('ok')))
            r = self.post({'message': msg, 'screen': screen}).json()
            self.assertEqual((len(fake.requests), 'chip' in r), (1, False), msg)

    def test_router_answers_a_lookup_from_the_data(self):
        os.environ['WILO_ROUTER'] = 'rules'
        saved = chat.router.route, chat.router_read.reply
        chat.router.route = lambda *a: {'ops': [], 'read': {'tool': 'exercise_history', 'name': 'squat'},
                                        'say': 'What you did last time on squat', 'rule': 'classifier:lookup'}
        chat.router_read.reply = lambda read, db, uid, today: 'Squat, last time Mon Dec 7: 3×5@225'
        try:
            fake = self.claude()
            r = self.post({'message': 'what did I squat last time?'}).json()
            self.assertEqual((fake.requests, r['reply']), ([], 'Squat, last time Mon Dec 7: 3×5@225'))
            chat.router_read.reply = lambda *a: None   # nothing to show: Claude answers
            fake = self.claude(message('end_turn', text('ok')))
            self.assertEqual(self.post({'message': 'and bench?', 'chatId': r['chatId']}).json()['reply'], 'ok')
            sent = json.dumps(fake.requests[0]['messages'], ensure_ascii=False)
            self.assertIn('3×5@225', sent)   # Claude sees the earlier answer
        finally:
            chat.router.route, chat.router_read.reply = saved

    def test_router_never_blocks_a_message(self):
        os.environ['WILO_ROUTER'] = 'rules'
        saved = chat.router.route
        chat.router.route = lambda *a: 1 / 0
        try:
            fake = self.claude(message('end_turn', text('ok')))
            self.assertEqual(self.post({'message': 'drop calf raise', 'screen': self.screen()}).json()['reply'], 'ok')
            self.assertEqual(len(fake.requests), 1)
        finally:
            chat.router.route = saved

