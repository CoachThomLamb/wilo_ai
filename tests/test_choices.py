"""Tests for wilo/choices.py (#255): offer_choices options that carry their action, run on tap without Claude.

    .venv/bin/python -m unittest tests.test_choices
"""

import asyncio
import json
import unittest

import test_chat
import test_tracker_pg
from test_chat import ME, OTHER, message, text, tool_use
from test_wilo_data import MINIMAL

from wilo import chat, choices
from wilo import data as wilo_data
from wilo import mcp_server as srv

NOW = __import__('datetime').datetime(2026, 12, 1, 12, tzinfo=__import__('datetime').timezone.utc)


class OptionsTest(unittest.TestCase):
    RUN = [{'tool': 'change_workout', 'input': {'doc_id': 'd', 'ops': [{'op': 'remove', 'exId': 'x1'}]}}]

    def test_strings_and_options_with_a_run(self):
        args = {'options': [{'label': ' Yes,  drop it ', 'run': self.RUN, 'reply': 'Dropped.'}, 'No']}
        self.assertEqual(choices.options(args), [('Yes, drop it', self.RUN), ('No', None)])
        self.assertEqual(chat.clean_choices(args), ['Yes, drop it', 'No'])

    def test_malformed_runs_are_bad_options(self):
        for run in ([], None, 'x', [{'tool': 'delete_workout', 'input': {}}], [{'tool': 'change_workout'}],
                    [{'tool': 'change_workout', 'input': 'x'}], self.RUN * (choices.MAX_RUN + 1)):
            self.assertIsNone(choices.clean({'options': [{'label': 'Yes', 'run': run}, 'No']}), run)
        self.assertIsNone(choices.clean({'options': [{'run': self.RUN}, 'No']}), 'no label')
        self.assertIsNone(choices.clean({'options': [{'label': 'No', 'run': self.RUN}, 'No']}), 'duplicate label')

    def test_tapped_only_answers_the_last_offer_with_a_run(self):
        offer = {'role': 'assistant', 'content': [text('Drop it?'), tool_use(choices.CHOICES, {'options': [
            {'label': 'Yes', 'run': self.RUN}, 'No']}, id='c1')]}
        self.assertEqual(choices.tapped([offer], ' Yes ')[1:], (self.RUN, choices.DONE))
        self.assertIsNone(choices.tapped([offer], 'No'), 'a plain option goes to Claude')
        self.assertIsNone(choices.tapped([offer], 'yes please'), 'typed text goes to Claude')
        later = [offer, {'role': 'user', 'content': 'x'}, {'role': 'assistant', 'content': [text('ok')]}]
        self.assertIsNone(choices.tapped(later, 'Yes'), 'an old offer cannot be tapped again')
        self.assertIsNone(choices.tapped([], 'Yes'))

    def test_the_tool_description_has_no_coaching(self):
        # coach.md is the only place for coaching instructions: the description says what the tool does.
        d = choices.TOOL['description'].lower()
        for word in ('should', 'always', 'never', 'prefer', 'when the user'):
            self.assertNotIn(word, d)


class TapTest(test_chat.ChatTest):
    """A tap over HTTP: POST /chat with the tapped label, the same as the tracker sends today (fe/chat.js pick()).
    Reuses ChatTest's fixture; its own tests run in test_chat (switched off below)."""

    def setUp(self):
        super().setUp()
        self.path = wilo_data.assign(self.db, ME, MINIMAL, write=True, now=NOW)['path']
        self.doc_id = self.path.rsplit('/', 1)[1]

    def offer(self, *opts, extra=()):
        fake = self.claude(message('tool_use', text('Front squats instead?'),
                                   tool_use(chat.CHOICES, {'options': list(opts)}, id='c1'), *extra))
        r = self.post({'message': 'swap squats?'}).json()
        self.assertEqual(len(fake.requests), 1)
        return r

    def rename(self, name='front squat'):
        return [{'tool': 'change_workout',
                 'input': {'doc_id': self.doc_id, 'ops': [{'op': 'set', 'exId': 'x1', 'fields': {'name': name}}]}}]

    def stored(self, chat_id):
        turns = sorted((k, v) for k, v in self.db.store.items() if k.startswith(f'chat_threads/{chat_id}/turns/'))
        return [m for _, t in turns for m in json.loads(t['messages'])]

    def test_a_tap_runs_the_action_without_claude(self):
        r = self.offer({'label': 'Yes, swap', 'run': self.rename(), 'reply': 'Swapped. Front squats it is.'}, 'No')
        self.assertEqual(r['choices'], ['Yes, swap', 'No'])
        fake = self.claude()  # no responses: any model call would fail
        tap = self.post({'message': 'Yes, swap', 'chatId': r['chatId']})
        self.assertEqual(tap.status_code, 200)
        self.assertEqual(fake.requests, [])
        self.assertEqual((tap.json()['reply'], tap.json()['tools']), ('Swapped. Front squats it is.', ['change_workout']))
        self.assertNotIn('choices', tap.json())
        self.assertEqual(self.db.store[self.path]['exercises'][0]['name'], 'front squat')
        # Stored so the chat replays it: the offer's result says what ran, then the reply shown.
        msgs = self.stored(r['chatId'])
        result = json.loads(msgs[2]['content'][0]['content'])
        self.assertEqual(msgs[2]['content'][0]['tool_use_id'], 'c1')
        self.assertEqual(result['tapped'], 'Yes, swap')
        self.assertTrue(result['ran'][0]['result']['ok'])
        self.assertEqual(msgs[2]['content'][1], {'type': 'text', 'text': 'Yes, swap'})
        self.assertEqual(msgs[3], {'role': 'assistant', 'content': [text('Swapped. Front squats it is.')]})
        # The next message goes to Claude with the whole chat, tap included, alternating roles.
        nxt = self.claude(message('end_turn', text('Nice.')))
        self.post({'message': 'thanks', 'chatId': r['chatId']})
        sent = nxt.requests[0]['messages']
        self.assertEqual(sent[:4], msgs)
        self.assertEqual(sent[4], {'role': 'user', 'content': 'thanks'})
        self.assertEqual([m['role'] for m in sent], ['user', 'assistant', 'user', 'assistant', 'user'])
        # No model call: nothing spent.
        usage = [v for k, v in self.db.store.items() if k.startswith(f"chat_threads/{r['chatId']}/usage/")]
        self.assertEqual(sorted(len(u['calls']) for u in usage), [0, 1, 1])

    def test_a_plain_option_or_typed_text_still_goes_to_claude(self):
        for said in ('No', 'yes but lighter'):
            r = self.offer({'label': 'Yes, swap', 'run': self.rename()}, 'No')
            fake = self.claude(message('end_turn', text('ok')))
            self.post({'message': said, 'chatId': r['chatId']})
            self.assertEqual(len(fake.requests), 1)
            self.assertEqual(fake.requests[0]['messages'][-1]['content'][0]['content'], chat.CHOICES_SHOWN)
        self.assertEqual(self.db.store[self.path]['exercises'][0]['name'], 'squats')

    def test_a_failed_dry_run_writes_nothing_and_goes_to_claude(self):
        bad = self.rename() + [{'tool': 'change_workout', 'input': {'doc_id': 'nope', 'ops': [{'op': 'remove', 'exId': 'x1'}]}}]
        r = self.offer({'label': 'Yes, swap', 'run': bad}, 'No')
        fake = self.claude(message('end_turn', text('That workout is gone.')))
        tap = self.post({'message': 'Yes, swap', 'chatId': r['chatId']}).json()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(tap['reply'], 'That workout is gone.')
        self.assertEqual(self.db.store[self.path]['exercises'][0]['name'], 'squats', 'first call not written either')

    def test_assign_runs_too_and_write_is_forced(self):
        run = [{'tool': 'assign_workout', 'input': {'workout': {**MINIMAL, 'name': 'arms'}, 'write': False}}]
        r = self.offer({'label': 'Save it', 'run': run}, 'Change something')
        self.claude()
        tap = self.post({'message': 'Save it', 'chatId': r['chatId']}).json()
        self.assertEqual(tap['reply'], choices.DONE)
        self.assertTrue(any(v.get('name') == 'arms' for k, v in self.db.store.items() if k.startswith(f'users/{ME}/workouts/')))

    def test_the_tap_acts_for_the_signed_in_user_only(self):
        run = [{'tool': 'assign_workout', 'input': {'workout': {**MINIMAL, 'name': 'arms'}}}]
        r = self.offer({'label': 'Save it', 'run': run}, 'No')
        chat.allowed_uids = lambda: {ME, OTHER}
        self.assertEqual(self.post({'message': 'Save it', 'chatId': r['chatId']}, token='other-token').status_code, 404)
        self.assertFalse(any(k.startswith(f'users/{OTHER}/workouts/') and v.get('name') == 'arms'
                             for k, v in self.db.store.items()))


for _name in dir(test_chat.ChatTest):
    if _name.startswith('test_') and _name not in TapTest.__dict__:
        setattr(TapTest, _name, None)


class RunCallsTest(unittest.TestCase):
    """run_calls: the piece POST /chat/apply can share. Dry run everything first, then write."""

    def setUp(self):
        from test_wilo_data import FakeDB
        self.db, self.saved = FakeDB(), (srv.db, srv.AUTH)
        srv.db, srv.AUTH = (lambda: self.db), True
        self.token = srv.CHAT_UID.set(ME)
        self.path = wilo_data.assign(self.db, ME, MINIMAL, write=True, now=NOW)['path']
        self.doc_id = self.path.rsplit('/', 1)[1]

    def tearDown(self):
        srv.CHAT_UID.reset(self.token)
        srv.db, srv.AUTH = self.saved

    def test_writes_only_when_every_dry_run_passes(self):
        ok_call = {'tool': 'change_workout', 'input': {'doc_id': self.doc_id, 'ops': [{'op': 'remove', 'exId': 'x1'}]}}
        bad = {'tool': 'change_workout', 'input': {'doc_id': self.doc_id, 'ops': [{'op': 'remove', 'exId': 'x9'}]}}
        ok, results = asyncio.run(choices.run_calls([ok_call, bad]))
        self.assertFalse(ok)
        self.assertEqual([r['ok'] for r in results], [True, False])
        self.assertEqual(len(self.db.store[self.path]['exercises']), 1)
        ok, results = asyncio.run(choices.run_calls([ok_call]))
        self.assertTrue(ok and results[0]['ok'] and not results[0].get('dryRun'))
        self.assertEqual(self.db.store[self.path]['exercises'], [])

    def test_only_plan_writes(self):
        ok, results = asyncio.run(choices.run_calls([{'tool': 'delete_workout', 'input': {'doc_id': self.doc_id}}]))
        self.assertFalse(ok)
        self.assertIn(self.path, self.db.store)


class TapOnPostgresTest(test_tracker_pg.ServerTestCase):
    """A tap's turn on Postgres: a 'rules' turn with no model call, its edit linked to the turn."""

    def test_a_tap_is_a_rules_turn_with_no_llm_call(self):
        doc_id = self.plan()
        run = [{'tool': 'change_workout', 'input': {'doc_id': doc_id, 'ops': [{'op': 'remove', 'exId': 'x3'}]}}]
        chat._client = test_chat.FakeClaude(message('tool_use', text('Drop calves?'), tool_use(
            chat.CHOICES, {'options': [{'label': 'Drop them', 'run': run}, 'Keep them']}, id='c1')))
        post = lambda body: self.http.post('/chat', json=body, headers=self.h())
        chat_id = post({'message': 'calves are sore'}).json()['chatId']
        chat._client = test_chat.FakeClaude()
        r = post({'message': 'Drop them', 'chatId': chat_id}).json()
        self.assertEqual(r['tools'], ['change_workout'])
        turns = self.conn.execute('SELECT id, route, route_rule, jsonb_array_length(messages), '
                                  '(SELECT count(*) FROM traces.llm_calls WHERE turn_id = t.id) '
                                  'FROM traces.turns t ORDER BY id').fetchall()
        self.assertEqual([t[1:] for t in turns], [('claude', None, 2, 1), ('rules', 'choice', 2, 0)])
        self.assertEqual(self.conn.execute("SELECT DISTINCT chat_thread_id, chat_turn FROM training.edits "
                                           "WHERE reason = 'change_workout'").fetchall(), [(chat_id, turns[1][0])])
        self.assertNotIn('x3', [e['exId'] for e in self.workouts()[doc_id]['exercises']])


if __name__ == '__main__':
    unittest.main()
