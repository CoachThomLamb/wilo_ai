"""Tests for wilo/chat.py: POST /chat over HTTP, in-process. Fake db, stubbed Firebase token check, and a scripted
stand-in for the Claude API (no network, no key).

    .venv/bin/python -m unittest discover tests
"""

import json
import unittest

import firebase_admin.auth
from anthropic.types.beta import BetaMessage
from starlette.testclient import TestClient
from test_wilo_data import FakeDB, MINIMAL, done

from wilo import chat
from wilo import mcp_server as srv

ME, OTHER = 'thom', 'someone-else'
TOKENS = {'my-token': ME, 'other-token': OTHER}
TRACKER = 'https://wilo2-1ee44.web.app'


def message(stop, *content):
    return BetaMessage.model_validate({
        'id': 'msg', 'type': 'message', 'role': 'assistant', 'model': chat.MODEL, 'stop_reason': stop,
        'stop_sequence': None, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'content': list(content)})


def text(t):
    return {'type': 'text', 'text': t}


def tool_use(name, args, id='tu1'):
    return {'type': 'tool_use', 'id': id, 'name': name, 'input': args}


class FakeClaude:
    """Returns the scripted responses in order and records every request."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []
        self.beta = self
        self.messages = self

    async def create(self, **req):
        self.requests.append(json.loads(json.dumps(req)))  # a snapshot: the caller keeps appending to its lists
        return self.responses.pop(0)


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB({
            f'users/{ME}/workouts/a': done('Bench press', [{'lbs': 135, 'reps': 10, 'done': True}], '2026-10-01T00:00:00Z'),
            f'users/{OTHER}/workouts/b': done('Bench press', [{'lbs': 225, 'reps': 5, 'done': True}], '2026-10-02T00:00:00Z'),
        })
        self.saved = srv.db, firebase_admin.auth.verify_id_token, srv.AUTH, chat._client, chat.allowed_uids
        srv.db = lambda: self.db
        firebase_admin.auth.verify_id_token = lambda tok: {'uid': TOKENS[tok]}
        srv.AUTH = True  # as hosted: outside /chat, tools would need an OAuth token
        chat.allowed_uids = lambda: {ME}
        self.http = TestClient(srv.make_server().streamable_http_app()).__enter__()

    def tearDown(self):
        self.http.__exit__(None, None, None)
        srv.db, firebase_admin.auth.verify_id_token, srv.AUTH, chat._client, chat.allowed_uids = self.saved

    def claude(self, *responses):
        chat._client = FakeClaude(*responses)
        return chat._client

    def post(self, body, token='my-token', origin=TRACKER):
        return self.http.post('/chat', json=body, headers={'Authorization': f'Bearer {token}', 'Origin': origin})

    def test_simple_reply_starts_a_chat(self):
        fake = self.claude(message('end_turn', text('Hi Thom.')))
        r = self.post({'message': 'hello'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['reply'], 'Hi Thom.')
        self.assertEqual(r.headers['access-control-allow-origin'], TRACKER)
        req = fake.requests[0]
        self.assertEqual(req['model'], chat.MODEL)
        self.assertEqual(req['fallbacks'], 'default')
        self.assertEqual(req['messages'], [{'role': 'user', 'content': 'hello'}])
        self.assertIn('Coaching method', req['system'][0]['text'])
        # Fixed prefix and the chat both cached for an hour (#143): rests between sets outlast 5 minutes.
        self.assertEqual(req['system'][0]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertNotIn('cache_control', req['system'][1])
        self.assertEqual(req['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertIn('Today is', req['system'][1]['text'])
        connector = [t.name for t in __import__('asyncio').run(srv.server.list_tools())]
        # The connector's tools in their order, then the chat-only offer_choices last (#246), so the cache holds.
        self.assertEqual([t['name'] for t in req['tools']], connector + [chat.CHOICES])
        self.assertNotIn(chat.CHOICES, connector)
        self.assertNotIn('choices', r.json())

    def test_the_workout_on_screen_goes_before_the_message(self):
        fake = self.claude(message('end_turn', text('Go.')))
        screen = {'docId': 'legs-1', 'name': 'Legs', 'finished': False, 'exercises': 4, 'sets': 12, 'done': 4,
                  'at': {'index': 2, 'name': 'Back Squat', 'set': 2, 'sets': 3}}
        self.post({'message': 'too heavy?', 'screen': screen})
        self.assertEqual(fake.requests[0]['messages'][0]['content'],
                         '[Tracker app, not typed by the user: workout "Legs" (docId legs-1); next up: exercise 2 of 4, '
                         'Back Squat, set 2 of 3; 4 of 12 sets done]\ntoo heavy?')

    def test_screen_line(self):
        done = {'docId': 'd', 'name': 'Push\nDay', 'finished': True, 'exercises': 3, 'sets': 9, 'done': 9, 'at': None}
        self.assertEqual(chat.screen_line(done),
                         '[Tracker app, not typed by the user: workout "Push Day" (docId d); finished; 9 of 9 sets done]')
        # No workout, or junk: no line, and the message still goes through.
        for junk in (None, {}, 'x', {'docId': 'd'}, {**done, 'sets': 'many'}, {**done, 'finished': False, 'at': {'index': 1}}):
            self.assertEqual(chat.screen_line(junk), '', junk)
        fake = self.claude(message('end_turn', text('ok')))
        self.assertEqual(self.post({'message': 'hi', 'screen': {'docId': 'd', 'sets': 'many'}}).status_code, 200)
        self.assertEqual(fake.requests[0]['messages'][0]['content'], 'hi')

    def test_tool_calls_act_on_the_signed_in_user(self):
        self.claude(message('tool_use', text('Checking.'), tool_use('exercise_history', {'name': 'bench'})),
                    message('end_turn', text('Last bench: 135 x 10.')))
        r = self.post({'message': 'what did I bench?'})
        self.assertEqual(r.json()['tools'], ['exercise_history'])
        result = chat._client.requests[1]['messages'][-1]['content'][0]
        self.assertFalse(result['is_error'])
        self.assertEqual([h['sets'][0]['lbs'] for h in json.loads(result['content'])['history']], [135])
        self.assertEqual(r.json()['reply'], 'Checking.\n\nLast bench: 135 x 10.')

    def test_writes_stay_dry_runs_unless_claude_passes_write(self):
        self.claude(message('tool_use', tool_use('assign_workout', {'workout': MINIMAL})), message('end_turn', text('Plan ready.')))
        before = dict(self.db.store)
        self.post({'message': 'plan legs'})
        workouts = lambda store: {k: v for k, v in store.items() if '/workouts/' in k}  # chat usage and threads do change
        self.assertEqual(workouts(self.db.store), workouts(before))

    def test_tool_errors_go_back_to_claude(self):
        self.claude(message('tool_use', tool_use('recent_workouts', {'status': 'nope'})),
                    message('end_turn', text('That failed.')))
        r = self.post({'message': 'x'})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(chat._client.requests[1]['messages'][-1]['content'][0]['is_error'])

    def test_next_message_replays_the_whole_chat_unchanged(self):
        first = self.claude(message('tool_use', {'type': 'thinking', 'thinking': '', 'signature': 'sig'},
                                    tool_use('recent_workouts', {})),
                            message('end_turn', text('You benched Monday.')))
        chat_id = self.post({'message': 'how am I doing?'}).json()['chatId']
        second = self.claude(message('end_turn', text('Sure.')))
        self.post({'message': 'thanks', 'chatId': chat_id})
        before = first.requests[1]
        after = second.requests[0]
        self.assertEqual(after['system'], before['system'])  # the context is frozen with the chat
        self.assertEqual(after['messages'][:3], before['messages'])
        self.assertEqual(after['messages'][3]['content'][0]['text'], 'You benched Monday.')
        self.assertEqual(after['messages'][4], {'role': 'user', 'content': 'thanks'})
        self.assertEqual(after['messages'][1]['content'][0], {'type': 'thinking', 'thinking': '', 'signature': 'sig'})

    # ---- offer_choices: tap-to-answer buttons (#246) ----

    def test_offer_choices_ends_the_turn_with_buttons(self):
        fake = self.claude(message('tool_use', text('Drop to 115 for the last set?'),
                                   tool_use(chat.CHOICES, {'options': ['Yes', ' No  thanks ']})))
        r = self.post({'message': 'that was hard'}).json()
        self.assertEqual(len(fake.requests), 1, 'no second model call just to say the buttons are up')
        self.assertEqual(r['reply'], 'Drop to 115 for the last set?')
        self.assertEqual(r['choices'], ['Yes', 'No thanks'])
        self.assertEqual(r['tools'], [chat.CHOICES])

    def test_the_answer_carries_the_owed_tool_result_and_replays_unchanged(self):
        first = self.claude(message('tool_use', text('Swap to dumbbells?'), tool_use(chat.CHOICES, {'options': ['Yes', 'No']}, id='c1')))
        chat_id = self.post({'message': 'bench is taken'}).json()['chatId']
        second = self.claude(message('end_turn', text('Done: dumbbell press.')))
        r = self.post({'message': 'Yes', 'chatId': chat_id}).json()
        msgs = second.requests[0]['messages']
        self.assertEqual(msgs[:2], first.requests[0]['messages'] + [msgs[1]])
        self.assertEqual(msgs[1]['content'][-1]['name'], chat.CHOICES)
        self.assertEqual(msgs[2], {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'c1', 'content': chat.CHOICES_SHOWN},
            {'type': 'text', 'text': 'Yes'}]})
        self.assertNotIn('choices', r)
        # The third message replays both stored turns as they were sent.
        third = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'thanks', 'chatId': chat_id})
        self.assertEqual(third.requests[0]['messages'][:3], msgs)
        self.assertEqual(third.requests[0]['messages'][-1], {'role': 'user', 'content': 'thanks'})

    def test_offer_choices_question_stands_in_for_missing_text(self):
        self.claude(message('tool_use', tool_use(chat.CHOICES, {'options': ['Mon', 'Wed'], 'question': 'Which day?'})))
        r = self.post({'message': 'move legs'}).json()
        self.assertEqual((r['reply'], r['choices']), ('Which day?', ['Mon', 'Wed']))

    def test_bad_choices_go_back_to_claude(self):
        fake = self.claude(message('tool_use', tool_use(chat.CHOICES, {'options': ['Yes']})),
                           message('end_turn', text('Want to drop the weight? Yes or no.')))
        r = self.post({'message': 'x'}).json()
        self.assertTrue(fake.requests[1]['messages'][-1]['content'][0]['is_error'])
        self.assertNotIn('choices', r)

    def test_choices_with_other_tools_run_the_normal_loop(self):
        fake = self.claude(message('tool_use', tool_use('exercise_names', {}, id='t1'),
                                   tool_use(chat.CHOICES, {'options': ['Squat', 'Leg press']}, id='t2')),
                           message('end_turn', text('Which one?')))
        r = self.post({'message': 'legs'}).json()
        results = fake.requests[1]['messages'][-1]['content']
        self.assertEqual([x['tool_use_id'] for x in results], ['t1', 't2'])
        self.assertEqual(results[1]['content'], chat.CHOICES_SHOWN)
        self.assertEqual((r['reply'], r['choices']), ('Which one?', ['Squat', 'Leg press']))

    def test_clean_choices(self):
        self.assertEqual(chat.clean_choices({'options': ['Yes', 'No']}), ['Yes', 'No'])
        for bad in (None, {}, {'options': 'Yes'}, {'options': ['Yes']}, {'options': ['a'] * 7},
                    {'options': ['Yes', 'Yes']}, {'options': ['Yes', '  ']}, {'options': ['Yes', 'x' * 61]},
                    {'options': ['Yes', 3]}):
            self.assertIsNone(chat.clean_choices(bad), bad)

    # ---- confirm chips: a tap that runs its action without Claude (#254) ----

    SAVE = {'options': ['Save it', 'Change something'], 'question': 'Add the todo?',
            'actions': [{'option': 'Save it', 'tool': 'add_todo', 'input': {'text': 'Buy chalk'}, 'done': 'Added.'}]}

    def offered(self, args=None):
        fake = self.claude(message('tool_use', tool_use(chat.CHOICES, args or self.SAVE, id='c1')))
        r = self.post({'message': 'remind me to buy chalk'}).json()
        self.assertEqual(len(fake.requests), 1)
        return r

    def todos(self):
        return [v['text'] for k, v in self.db.store.items() if f'users/{ME}/todos/' in k]

    def test_a_tap_on_an_action_runs_it_with_no_model_call(self):
        chat_id = self.offered()['chatId']
        spent = self.db.store[f'chat_spend/{ME}']['usd']
        fake = self.claude()  # no responses: any model call would fail
        r = self.post({'message': 'Save it', 'chatId': chat_id,
                       'screen': {'docId': 'd', 'name': 'Legs', 'finished': True, 'exercises': 1, 'sets': 1, 'done': 1}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(fake.requests, [])
        self.assertEqual((r.json()['reply'], r.json()['tools']), ('Added.', ['add_todo']))
        self.assertEqual(self.todos(), ['Buy chalk'])
        usage = [v for k, v in self.db.store.items() if k.startswith(f'chat_threads/{chat_id}/usage/')]
        self.assertEqual([(u['calls'], u.get('direct')) for u in usage if not u['calls']], [([], 'add_todo')])
        self.assertEqual(self.db.store[f'chat_spend/{ME}']['usd'], spent, 'a tap costs nothing')
        # The next message replays it as stored: the owed result says what ran, then the tap, then the done line.
        nxt = self.claude(message('end_turn', text('Anything else?')))
        self.post({'message': 'thanks', 'chatId': chat_id})
        msgs = nxt.requests[0]['messages']
        result, tap = msgs[2]['content']
        self.assertEqual((result['tool_use_id'], result['is_error']), ('c1', False))
        self.assertIn('The user tapped "Save it". Its action ran without you: add_todo {"text": "Buy chalk"}',
                      result['content'])
        self.assertEqual(tap, {'type': 'text', 'text': 'Save it'})
        self.assertEqual(msgs[3], {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Added.'}]})
        self.assertEqual(msgs[4], {'role': 'user', 'content': 'thanks'})

    def test_an_option_without_an_action_goes_to_claude(self):
        chat_id = self.offered()['chatId']
        fake = self.claude(message('end_turn', text('What should change?')))
        r = self.post({'message': 'Change something', 'chatId': chat_id}).json()
        self.assertEqual(r['reply'], 'What should change?')
        self.assertEqual(fake.requests[0]['messages'][2]['content'][0]['content'], chat.CHOICES_SHOWN)
        self.assertEqual(self.todos(), [])

    def test_typing_something_else_goes_to_claude(self):
        chat_id = self.offered()['chatId']
        fake = self.claude(message('end_turn', text('Sure.')))
        self.post({'message': 'Save it but make it magnesium', 'chatId': chat_id})
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.todos(), [])

    def test_a_failed_action_hands_the_turn_to_claude(self):
        bad = {**self.SAVE, 'actions': [{**self.SAVE['actions'][0], 'tool': 'update_todo',
                                         'input': {'doc_id': 'nope', 'done': True}}]}
        chat_id = self.offered(bad)['chatId']
        fake = self.claude(message('end_turn', text("Couldn't find that todo.")))
        r = self.post({'message': 'Save it', 'chatId': chat_id}).json()
        self.assertEqual(r['reply'], "Couldn't find that todo.")
        result = fake.requests[0]['messages'][2]['content'][0]
        self.assertTrue(result['is_error'])
        self.assertIn('Its action failed, so the turn is yours', result['content'])

    def test_a_dry_run_is_not_done(self):
        # The coach forgot write: true, so nothing was saved: "Saved." would be a lie, so Claude takes the turn.
        dry = {**self.SAVE, 'actions': [{**self.SAVE['actions'][0], 'tool': 'assign_workout',
                                         'input': {'workout': MINIMAL}, 'done': 'Saved.'}]}
        chat_id = self.offered(dry)['chatId']
        fake = self.claude(message('end_turn', text('Saving it properly now.')))
        r = self.post({'message': 'Save it', 'chatId': chat_id}).json()
        self.assertEqual(r['reply'], 'Saving it properly now.')
        self.assertTrue(fake.requests[0]['messages'][2]['content'][0]['is_error'])

    def test_took(self):
        self.assertTrue(chat.took('{"ok": true, "docId": "x"}'))
        self.assertTrue(chat.took('plain text'))
        self.assertFalse(chat.took('{"ok": false, "errors": ["not found"]}'))
        self.assertFalse(chat.took('{"ok": true, "dryRun": true}'))

    def test_bad_actions_go_back_to_claude(self):
        for bad in ([{'option': 'Nope', 'tool': 'add_todo', 'input': {}, 'done': 'x'}],
                    [{'option': 'Save it', 'tool': 'rm_rf', 'input': {}, 'done': 'x'}],
                    [{'option': 'Save it', 'tool': chat.CHOICES, 'input': {}, 'done': 'x'}],
                    [{'option': 'Save it', 'tool': 'add_todo', 'input': {}, 'done': ' '}],
                    [{'option': 'Save it', 'tool': 'add_todo', 'input': {}, 'done': 'x'}] * 2):
            fake = self.claude(message('tool_use', tool_use(chat.CHOICES, {**self.SAVE, 'actions': bad})),
                               message('end_turn', text('Save it?')))
            r = self.post({'message': 'x'}).json()
            self.assertEqual(fake.requests[1]['messages'][-1]['content'][0]['content'], chat.BAD_CHOICES, bad)
            self.assertNotIn('choices', r)

    def test_tapped(self):
        offer_ = {'role': 'assistant', 'content': [tool_use(chat.CHOICES, self.SAVE, id='c1')]}
        self.assertEqual(chat.tapped([offer_], ' Save  it '), ('c1', 'Save it', {
            'tool': 'add_todo', 'input': {'text': 'Buy chalk'}, 'done': 'Added.'}))
        self.assertIsNone(chat.tapped([offer_], 'Change something'))
        self.assertIsNone(chat.tapped([], 'Save it'))
        self.assertIsNone(chat.tapped([offer_, {'role': 'user', 'content': 'x'}], 'Save it'))
        both = {'role': 'assistant', 'content': [tool_use('list_todos', {}, id='t'), *offer_['content']]}
        self.assertIsNone(chat.tapped([both], 'Save it'))

    def test_an_idle_chat_starts_fresh(self):
        # #143: after an hour the cache has expired, so carrying the chat would rewrite it all at 2x
        self.claude(message('end_turn', text('Hi.')))
        old = self.post({'message': 'hello'}).json()['chatId']
        for k, v in self.db.store.items():
            if k.startswith(f'chat_threads/{old}/turns/'):
                v['at'] = '2026-01-01T09:00:00+00:00'
        nxt = self.claude(message('end_turn', text('Hi again.')))
        new = self.post({'message': 'back', 'chatId': old}).json()['chatId']
        self.assertNotEqual(new, old)
        self.assertEqual(nxt.requests[0]['messages'], [{'role': 'user', 'content': 'back'}])
        self.assertEqual(self.db.store[f'chat_threads/{new}']['uid'], ME)

    def test_refusal_stores_nothing(self):
        self.claude(message('refusal'))
        chat_id = self.post({'message': 'x'}).json()['chatId']
        nxt = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'y', 'chatId': chat_id})
        self.assertEqual(nxt.requests[0]['messages'], [{'role': 'user', 'content': 'y'}])

    def test_usage_is_saved_per_request_refusals_too(self):
        # #143: the real token counts, one doc per request with every model call, next to its chat
        self.claude(message('tool_use', tool_use('exercise_history', {'name': 'bench'})), message('end_turn', text('ok')))
        chat_id = self.post({'message': 'bench?'}).json()['chatId']
        self.claude(message('refusal'))
        self.post({'message': 'x', 'chatId': chat_id})
        docs = sorted((k, v) for k, v in self.db.store.items() if k.startswith(f'chat_threads/{chat_id}/usage/'))
        self.assertEqual(len(docs), 2)
        first, refused = docs[0][1], docs[1][1]
        self.assertEqual(first['uid'], ME)
        self.assertEqual([c['stop'] for c in first['calls']], ['tool_use', 'end_turn'])
        self.assertEqual(first['calls'][0]['tools'], ['exercise_history'])
        self.assertEqual(first['calls'][0]['usage']['input_tokens'], 10)
        self.assertEqual(first['calls'][0]['model'], chat.MODEL)
        self.assertEqual([c['stop'] for c in refused['calls']], ['refusal'])

    def test_someone_elses_chat_is_not_found(self):
        self.claude(message('end_turn', text('hi')))
        chat_id = self.post({'message': 'hello'}).json()['chatId']
        chat.allowed_uids = lambda: {ME, OTHER}
        self.assertEqual(self.post({'message': 'hi', 'chatId': chat_id}, token='other-token').status_code, 404)

    def test_refuses_bad_token_unlisted_user_and_bad_body(self):
        self.claude()
        self.assertEqual(self.post({'message': 'hi'}, token='forged').status_code, 401)
        self.assertEqual(self.post({'message': 'hi'}, token='other-token').status_code, 403)
        self.assertEqual(self.post({'message': ''}).status_code, 400)
        self.assertEqual(self.post({'message': 'x' * (chat.MAX_MESSAGE + 1)}).status_code, 400)
        self.assertEqual(chat._client.requests, [])

    def test_access_tells_a_new_account_it_is_on_the_waitlist(self):
        get = lambda token: self.http.get('/chat/access', headers={'Authorization': f'Bearer {token}', 'Origin': TRACKER})
        self.assertEqual(get('my-token').json(), {'open': True})
        closed = get('other-token')
        self.assertEqual(closed.json(), {'open': False, 'message': chat.WAITLIST_REPLY})
        self.assertEqual(closed.headers['access-control-allow-origin'], TRACKER)
        self.assertEqual(get('forged').status_code, 401)
        self.claude()
        refused = self.post({'message': 'hi'}, token='other-token')  # trying to chat anyway: same words
        self.assertEqual((refused.status_code, refused.json()['error']), (403, chat.WAITLIST_REPLY))

    def test_feedback_is_saved_per_chat_for_its_owner_only(self):
        self.claude(message('end_turn', text('hi')))
        chat_id = self.post({'message': 'hello'}).json()['chatId']
        rate = lambda body, token='my-token': self.http.post(
            '/chat/feedback', json=body, headers={'Authorization': f'Bearer {token}', 'Origin': TRACKER})
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'great'}).status_code, 200)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'great', 'note': ' knew my last leg day '}).status_code, 200)
        doc = self.db.store[f'chat_feedback/{chat_id}']
        self.assertEqual((doc['uid'], doc['rating'], doc['note']), (ME, 'great', 'knew my last leg day'))
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'meh'}).status_code, 400)  # not one of the three
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'bad'}, token='other-token').status_code, 404)
        self.assertEqual(rate({'chatId': 'nope', 'rating': 'bad'}).status_code, 404)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'bad'}, token='forged').status_code, 401)
        self.assertEqual(self.db.store[f'chat_feedback/{chat_id}']['rating'], 'great')

    def test_daily_cap(self):
        saved, chat.DAILY_LIMIT = chat.DAILY_LIMIT, 1
        try:
            self.claude(message('end_turn', text('hi')))
            self.assertEqual(self.post({'message': 'one'}).status_code, 200)
            self.assertEqual(self.post({'message': 'two'}).status_code, 429)
        finally:
            chat.DAILY_LIMIT = saved

    def test_spend_cap(self):
        # A user's chat stops answering once it has cost SPEND_LIMIT dollars; the owner has no cap.
        saved = chat.SPEND_LIMIT, chat.uncapped_uids
        chat.SPEND_LIMIT, chat.uncapped_uids = 1e-6, lambda: set()   # below one message at any model's price
        try:
            self.claude(message('end_turn', text('hi')))
            self.assertEqual(self.post({'message': 'one'}).status_code, 200)
            self.assertGreater(self.db.store[f'chat_spend/{ME}']['usd'], 0)
            r = self.post({'message': 'two'})
            self.assertEqual(r.status_code, 402)
            self.assertEqual(r.json()['error'], chat.SPEND_LIMIT_REPLY)
            self.assertEqual(len(chat._client.requests), 1)  # the capped message never reached Claude
            chat.uncapped_uids = lambda: {ME}
            self.claude(message('end_turn', text('hi')))
            self.assertEqual(self.post({'message': 'three'}).status_code, 200)
        finally:
            chat.SPEND_LIMIT, chat.uncapped_uids = saved

    def test_spend_adds_up_across_messages(self):
        saved, chat.uncapped_uids = chat.uncapped_uids, lambda: set()
        try:
            self.claude(message('end_turn', text('a')), message('end_turn', text('b')))
            self.post({'message': 'one'})
            once = self.db.store[f'chat_spend/{ME}']['usd']
            self.post({'message': 'two'})
            self.assertAlmostEqual(self.db.store[f'chat_spend/{ME}']['usd'], 2 * once)
        finally:
            chat.uncapped_uids = saved

    def test_unpriced_model_counts_at_the_dearest_price(self):
        call = {'model': 'claude-unknown', 'usage': {'input_tokens': 1_000_000}}
        self.assertEqual(chat.token_cost.call_cost(call), max(p[0] for p in chat.token_cost.PRICES.values()))

    def test_cors_preflight_only_for_tracker_hosts(self):
        ok = self.http.options('/chat', headers={'Origin': 'https://wilo2-1ee44--pr-12-abc.web.app'})
        self.assertEqual(ok.status_code, 204)
        self.assertIn('Authorization', ok.headers['access-control-allow-headers'])
        bad = self.http.options('/chat', headers={'Origin': 'https://evil.example'})
        self.assertNotIn('access-control-allow-origin', bad.headers)
        for host in ('https://hiwilo.com', 'https://www.hiwilo.com'):  # the live domain serves the tracker too
            r = self.http.options('/chat', headers={'Origin': host})
            self.assertEqual(r.headers['access-control-allow-origin'], host)
        fake = self.http.options('/chat', headers={'Origin': 'https://hiwilo.com.evil.example'})
        self.assertNotIn('access-control-allow-origin', fake.headers)

    def test_runaway_loop_stops(self):
        self.claude(*[message('tool_use', tool_use('exercise_names', {}, id=f't{i}')) for i in range(chat.MAX_STEPS)])
        r = self.post({'message': 'loop'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('more steps', r.json()['reply'])

    def test_uid_does_not_leak_out_of_chat(self):
        self.claude(message('end_turn', text('hi')))
        self.post({'message': 'hello'})
        self.assertIsNone(srv.CHAT_UID.get())


if __name__ == '__main__':
    unittest.main()
