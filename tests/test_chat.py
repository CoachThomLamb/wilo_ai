"""Tests for wilo/chat.py: POST /chat over HTTP, in-process. A throwaway Postgres (see tests/pg_testdb.py), a stubbed
Firebase token check, and a scripted stand-in for the Claude API (no network, no key).

    .venv/bin/python -m unittest discover tests
"""

import json
import unittest
import unittest.mock

import firebase_admin.auth
from anthropic.types.beta import BetaMessage
from pg_testdb import DatabaseTestCase
from starlette.testclient import TestClient
from test_wilo_data import MINIMAL, done

from wilo import chat, token_cost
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


class ChatTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.seed({(ME, 'a'): done('Bench press', [{'lbs': 135, 'reps': 10, 'done': True}], '2026-10-01T00:00:00Z'),
                   (OTHER, 'b'): done('Bench press', [{'lbs': 225, 'reps': 5, 'done': True}], '2026-10-02T00:00:00Z')})
        self.saved = srv.db, srv.store, firebase_admin.auth.verify_id_token, srv.AUTH, chat._client, chat.allowed_uids, chat.open_to_all
        srv.db, srv.store = (lambda: None), (lambda: self.conn)  # db(): only the Firebase app for the token check
        self.a = self.conn.execute("SELECT id FROM training.workouts WHERE doc_id = 'a'").fetchone()[0]
        firebase_admin.auth.verify_id_token = lambda tok: {'uid': TOKENS[tok]}
        srv.AUTH = True  # as hosted: outside /chat, tools would need an OAuth token
        chat.allowed_uids = lambda: {ME}
        chat.open_to_all = lambda: False  # the invite list; test_open_to_every_account turns it on
        self.http = TestClient(srv.make_server().streamable_http_app()).__enter__()

    def tearDown(self):
        self.http.__exit__(None, None, None)
        srv.db, srv.store, firebase_admin.auth.verify_id_token, srv.AUTH, chat._client, chat.allowed_uids, chat.open_to_all = self.saved

    def rows(self, query, *args):
        return self.conn.execute(query, args).fetchall()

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
        connector = [t.name for t in __import__('asyncio').run(srv.server.list_tools()) if t.name not in chat.CHAT_SKIPS]
        # The connector's tools in their order (less the ones the chat skips), then offer_choices last (#246).
        self.assertEqual([t['name'] for t in req['tools']], connector + [chat.CHOICES])
        self.assertNotIn(chat.CHOICES, connector)
        self.assertNotIn('choices', r.json())

    def test_unused_tools_stay_out_of_the_chat(self):
        names = [t['name'] for t in __import__('asyncio').run(chat.tools())]
        self.assertFalse(chat.CHAT_SKIPS & set(names))
        self.assertTrue({'change_workout', 'assign_workout', 'update_profile', chat.CHOICES} <= set(names))

    def test_the_workout_on_screen_goes_before_the_message(self):
        fake = self.claude(message('end_turn', text('Go.')))
        screen = {'docId': 'a', 'name': 'Legs', 'finished': False, 'exercises': 4, 'sets': 12, 'done': 4,
                  'at': {'index': 2, 'name': 'Back Squat', 'set': 2, 'sets': 3}}
        self.post({'message': 'too heavy?', 'screen': screen})
        self.assertEqual(fake.requests[0]['messages'][0]['content'],
                         f'[Tracker app, not typed by the user: workout "Legs" (workout {self.a}); next up: exercise 2 of 4, '
                         'Back Squat, set 2 of 3; 4 of 12 sets done]\ntoo heavy?')

    def test_screen_line(self):
        done = {'docId': 'd', 'name': 'Push\nDay', 'finished': True, 'exercises': 3, 'sets': 9, 'done': 9, 'at': None}
        self.assertEqual(chat.screen_line(done, 12),
                         '[Tracker app, not typed by the user: workout "Push Day" (workout 12); finished; 9 of 9 sets done]')
        self.assertIn('(not saved yet)', chat.screen_line(done))  # logged with no plan, before its first save
        # The tracker knows a workout by its docId; the coach's tools by its id, and only the user's own.
        self.assertEqual(chat.screen_workout(self.conn, ME, {'docId': 'a'}), self.a)
        self.assertIsNone(chat.screen_workout(self.conn, ME, {'docId': 'b'}))
        self.assertIsNone(chat.screen_workout(self.conn, ME, 'x'))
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
        self.assertEqual(r.json()['reply'], 'Last bench: 135 x 10.')  # text between tool calls isn't shown (#287)

    def test_notes_between_tool_calls_are_not_shown(self):
        self.claude(message('tool_use', text('Sets need reps and done.'), tool_use('exercise_names', {})),
                    message('tool_use', text('Retrying.'), tool_use('exercise_names', {}, id='t2')),
                    message('end_turn', text('Plank 3x30s is in your Tracker.')))
        self.assertEqual(self.post({'message': 'add planks'}).json()['reply'], 'Plank 3x30s is in your Tracker.')

    def test_no_text_at_the_end_falls_back_to_the_latest_text(self):
        self.claude(message('tool_use', text('Moved legs to Sunday.'), tool_use('exercise_names', {})),
                    message('end_turn'))
        self.assertEqual(self.post({'message': 'move legs'}).json()['reply'], 'Moved legs to Sunday.')

    def test_writes_stay_dry_runs_unless_claude_passes_write(self):
        self.claude(message('tool_use', tool_use('assign_workout', MINIMAL)), message('end_turn', text('Plan ready.')))
        count = lambda: self.rows('SELECT count(*) FROM training.edits')
        before = count()
        self.post({'message': 'plan legs'})
        self.assertEqual(count(), before)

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

    def test_an_idle_chat_starts_fresh(self):
        # #143: after an hour the cache has expired, so carrying the chat would rewrite it all at 2x
        self.claude(message('end_turn', text('Hi.')))
        old = self.post({'message': 'hello'}).json()['chatId']
        self.conn.execute("UPDATE traces.turns SET at = at - interval '2 hours'")
        self.conn.execute("UPDATE traces.threads SET created_at = created_at - interval '2 hours'")
        nxt = self.claude(message('end_turn', text('Hi again.')))
        new = self.post({'message': 'back', 'chatId': old}).json()['chatId']
        self.assertNotEqual(new, old)
        self.assertEqual(nxt.requests[0]['messages'], [{'role': 'user', 'content': 'back'}])
        self.assertEqual(self.rows('SELECT uid FROM traces.threads WHERE id = %s', new), [(ME,)])

    def test_refusal_stores_nothing(self):
        self.claude(message('refusal'))
        chat_id = self.post({'message': 'x'}).json()['chatId']
        nxt = self.claude(message('end_turn', text('ok')))
        self.post({'message': 'y', 'chatId': chat_id})
        self.assertEqual(nxt.requests[0]['messages'], [{'role': 'user', 'content': 'y'}])

    def test_usage_is_saved_per_request_refusals_too(self):
        # #143: the real token counts, a row per model call, under the request's turn
        self.claude(message('tool_use', tool_use('exercise_history', {'name': 'bench'})), message('end_turn', text('ok')))
        chat_id = self.post({'message': 'bench?'}).json()['chatId']
        self.claude(message('refusal'))
        self.post({'message': 'x', 'chatId': chat_id})
        calls = self.rows('SELECT t.id, c.uid, c.finish_reason, c.input_tokens, c.response_model FROM traces.llm_calls c '
                          'JOIN traces.turns t ON t.id = c.turn_id WHERE t.thread_id = %s ORDER BY t.id, c.seq', chat_id)
        self.assertEqual([c[1:] for c in calls], [(ME, 'tool_use', 10, chat.MODEL), (ME, 'end_turn', 10, chat.MODEL),
                                                  (ME, 'refusal', 10, chat.MODEL)])
        self.assertEqual(len({c[0] for c in calls}), 2)  # two requests
        self.assertEqual(self.rows('SELECT tool_name FROM traces.tool_calls'), [('exercise_history',)])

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

    def test_open_to_every_account(self):
        """The default (WILO_CHAT_OPEN unset): any signed-in account chats, no invite list."""
        chat.open_to_all = lambda: True
        get = lambda token: self.http.get('/chat/access', headers={'Authorization': f'Bearer {token}', 'Origin': TRACKER})
        self.assertEqual(get('other-token').json(), {'open': True})
        self.assertEqual(get('forged').status_code, 401)
        self.claude(message('end_turn', text('hi')))
        self.assertEqual(self.post({'message': 'hi'}, token='other-token').status_code, 200)

    def test_feedback_is_saved_per_chat_for_its_owner_only(self):
        self.claude(message('end_turn', text('hi')))
        chat_id = self.post({'message': 'hello'}).json()['chatId']
        rate = lambda body, token='my-token': self.http.post(
            '/chat/feedback', json=body, headers={'Authorization': f'Bearer {token}', 'Origin': TRACKER})
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'good'}).status_code, 200)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'good', 'note': ' knew my last leg day '}).status_code, 200)
        feedback = lambda: self.rows('SELECT uid, rating, note FROM traces.feedback WHERE thread_id = %s', chat_id)
        self.assertEqual(feedback(), [(ME, 'good', 'knew my last leg day')])
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'meh'}).status_code, 400)  # not one of the three
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'great'}).status_code, 400)  # the old top choice
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'bad'}, token='other-token').status_code, 404)
        self.assertEqual(rate({'chatId': 'nope', 'rating': 'bad'}).status_code, 404)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'bad'}, token='forged').status_code, 401)
        self.assertEqual(feedback(), [(ME, 'good', 'knew my last leg day')])

    def test_today_is_the_users_own(self):
        """The coach's date is the phone's time zone, in its context and its tools, and doesn't leak out."""
        seen = []
        with unittest.mock.patch.object(srv.wilo_data, 'current', lambda db, uid, day: seen.append(day) or 'none'):
            for tz in ('Pacific/Kiritimati', 'Pacific/Pago_Pago'):  # 25 hours apart: never the same day
                self.claude(message('tool_use', tool_use('current_workout', {})), message('end_turn', text('ok')))
                r = self.post({'message': 'hi', 'tz': tz})
                self.assertEqual(r.status_code, 200)
                ctx = self.conn.execute('SELECT context FROM traces.threads WHERE id = %s', [r.json()['chatId']]).fetchone()[0]
                self.assertIn(tz, ctx)
                self.assertIn(seen[-1], ctx)
        self.assertEqual(len(set(seen)), 2)
        self.assertIsNone(srv.CHAT_TZ.get())
        for bad in ('Not/AZone', '../../etc/passwd', 7, None, ''):
            self.assertEqual(srv.zone(bad), srv.TZ)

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
            self.assertGreater(chat.spent(self.conn, ME), 0)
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
            once = chat.spent(self.conn, ME)
            self.post({'message': 'two'})
            self.assertAlmostEqual(chat.spent(self.conn, ME), 2 * once)
        finally:
            chat.uncapped_uids = saved

    def test_unpriced_model_counts_at_the_dearest_price(self):
        call = {'model': 'claude-unknown', 'usage': {'input_tokens': 1_000_000}}
        self.assertEqual(token_cost.call_cost(call), max(p[0] for p in token_cost.PRICES.values()))

    def test_sonnet_cache_reads_cost_ten_cents_a_million(self):
        call = {'model': 'claude-sonnet-5-5', 'usage': {'cache_read_input_tokens': 1_000_000}}
        self.assertAlmostEqual(token_cost.call_cost(call), 0.10)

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
