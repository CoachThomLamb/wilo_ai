"""The tracker (#241): its API (wilo/tracker_api.py) over HTTP in-process, the log -> rows save
(wilo/data.py save_log), live updates (NOTIFY trigger, LISTEN hub, the event stream) and the chat's own records in
traces (wilo/chat.py). Stubbed Firebase token check and Claude; on a throwaway Postgres (see tests/pg_testdb.py).
Every name here is made up."""

import asyncio
import json
import os
import threading
import time
from datetime import timedelta

import firebase_admin.auth
import psycopg
from starlette.testclient import TestClient

from pg_testdb import URL, DatabaseTestCase
from test_chat import FakeClaude, message, text, tool_use
from test_wilo_data import LEGS, NOW, OTHER, UID, assign
from wilo import chat, tracker_api
from wilo import data as wilo_data
from wilo import mcp_server as srv

TOKENS = {'my-token': UID, 'other-token': OTHER}
TRACKER = 'https://hiwilo.com'


class ServerTestCase(DatabaseTestCase):
    """The connector's HTTP app: store() is the test database, Firestore is off limits."""

    def setUp(self):
        super().setUp()
        self.saved = (srv.store, srv.db, firebase_admin.auth.verify_id_token, chat._client, chat.allowed_uids,
                      os.environ.get('WILO_DATABASE_URL'))
        os.environ['WILO_DATABASE_URL'] = URL
        srv.store, srv.db = (lambda: self.conn), (lambda: None)  # db(): only the Firebase app for the token check
        firebase_admin.auth.verify_id_token = lambda tok: {'uid': TOKENS[tok]}
        chat.allowed_uids = lambda: {UID, OTHER}
        self.http = TestClient(srv.make_server().streamable_http_app()).__enter__()

    def tearDown(self):
        self.http.__exit__(None, None, None)
        srv.store, srv.db, firebase_admin.auth.verify_id_token, chat._client, chat.allowed_uids, url = self.saved
        if url is None:
            os.environ.pop('WILO_DATABASE_URL', None)
        else:
            os.environ['WILO_DATABASE_URL'] = url

    def h(self, token='my-token'):
        return {'Authorization': f'Bearer {token}', 'Origin': TRACKER}

    def workouts(self, token='my-token'):
        r = self.http.get('/tracker/workouts', headers=self.h(token))
        self.assertEqual(r.status_code, 200, r.text)
        return {w['docId']: w for w in r.json()['workouts']}

    def save(self, body, token='my-token'):
        return self.http.post('/tracker/save', json=body, headers=self.h(token))

    def plan(self, uid=UID, now=NOW):
        """The coach plans LEGS; returns the doc id the tracker knows it by."""
        wid = assign(self.conn, uid, LEGS, now=now)['id']
        return self.conn.execute('SELECT doc_id FROM training.workouts WHERE id = %s', [wid]).fetchone()[0]

    def drop_calves(self, doc_id, uid=UID):
        """(workout id, ops) for the coach taking the calf raises (exId x3) out of the user's workout."""
        wid, ex = self.conn.execute("SELECT w.id, we.id FROM training.workouts w JOIN training.workout_exercises we "
                                    "ON we.workout_id = w.id WHERE w.uid = %s AND w.doc_id = %s AND we.ex_key = 'x3'",
                                    [uid, doc_id]).fetchone()
        return wid, [{'op': 'remove', 'exercise_id': ex}]


def tick(log, ex=0, i=0, **values):
    """The tracker's log with one set changed (ticked by default)."""
    log = json.loads(json.dumps(log))
    log[ex]['sets'][i].update({'done': True, **values})
    return log


class TrackerApiTest(ServerTestCase):
    def test_everything_needs_sign_in(self):
        for method, path in (('get', '/tracker/workouts'), ('post', '/tracker/save'), ('post', '/tracker/move'),
                             ('get', '/tracker/records'),
                             ('get', '/tracker/events')):
            with self.subTest(path=path):
                r = getattr(self.http, method)(path, headers={'Authorization': 'Bearer forged', 'Origin': TRACKER})
                self.assertEqual(r.status_code, 401)
                self.assertEqual(r.headers['access-control-allow-origin'], TRACKER)
        self.assertEqual(self.http.options('/tracker/save', headers={'Origin': TRACKER}).status_code, 204)
        self.assertNotIn('access-control-allow-origin',
                         self.http.options('/tracker/save', headers={'Origin': 'https://evil.example'}).headers)

    def test_a_workout_from_plan_to_done(self):
        doc_id = self.plan()
        w = self.workouts()[doc_id]
        self.assertEqual((w['status'], w['log'], len(w['exercises'])), ('planned', [], 3))
        log = [{**x, 'note': ''} for x in w['exercises']]  # the tracker copies the plan into its log
        out = self.save({'docId': doc_id, 'status': 'in progress', 'log': tick(log, lbs=140)}).json()
        w = self.workouts()[doc_id]
        self.assertEqual(out, {'ok': True, 'updatedAt': w['updatedAt']})  # the client's next base (#302)
        self.assertEqual(w['status'], 'in progress')
        self.assertEqual(w['log'][0]['sets'][0], {'lbs': 140, 'reps': 5, 'done': True})
        self.assertEqual(w['exercises'][0]['sets'][0], {'lbs': 135, 'reps': 5, 'done': False})  # the plan is the coach's
        self.assertIn('startedAt', w)
        who = self.conn.execute("SELECT DISTINCT by, source FROM training.edits WHERE reason IS NULL").fetchall()
        self.assertEqual(who, [('user', 'tracker')])
        # Finish, with a rating; then reopen: finishedAt stays, like Firestore.
        self.save({'docId': doc_id, 'status': 'done', 'finishedAt': '2026-10-08T15:00:00.000Z', 'log': tick(log)})
        self.save({'docId': doc_id, 'rating': 'great'})
        w = self.workouts()[doc_id]
        self.assertEqual((w['status'], w['finishedAt'], w['rating']), ('done', '2026-10-08T15:00:00.000Z', 'great'))
        self.save({'docId': doc_id, 'status': 'in progress'})
        self.assertEqual(self.workouts()[doc_id]['finishedAt'], '2026-10-08T15:00:00.000Z')
        self.assertEqual(self.save({'docId': doc_id, 'status': 'finished'}).status_code, 400)

    def move(self, doc_id, day, token='my-token'):
        return self.http.post('/tracker/move', json={'docId': doc_id, 'day': day}, headers=self.h(token))

    def test_move_a_planned_workout(self):
        doc_id = self.plan()
        before = self.workouts()[doc_id]
        r = self.move(doc_id, '2026-10-20')
        self.assertEqual((r.status_code, r.json()), (200, {'ok': True, 'assignedFor': '2026-10-20'}))
        self.assertEqual(self.workouts()[doc_id], {**before, 'assignedFor': '2026-10-20'})  # only its day changed
        self.assertEqual(self.move(doc_id, '2026-10-20').status_code, 200)  # again: nothing to do
        self.assertEqual(self.conn.execute("SELECT by, source, new FROM training.edits WHERE field = 'date'").fetchall(),
                         [('user', 'tracker', '2026-10-20')])
        # The coach reads the new day.
        self.assertIn('2026-10-20', wilo_data.summary(self.conn, UID, '2026-10-08'))
        self.assertIn('next planned: 2026-10-20', wilo_data.current(self.conn, UID, before['assignedFor']))

    def test_move_refuses_what_is_not_the_users_or_not_planned(self):
        doc_id = self.plan()
        before = self.workouts()[doc_id]
        self.assertEqual(self.move(doc_id, '2026-10-20', 'other-token').status_code, 404)
        self.assertEqual(self.move(doc_id, '2026-10-20', 'forged').status_code, 401)
        self.assertEqual(self.move('no-such', '2026-10-20').status_code, 404)
        for day in (None, '', '2026-02-30', 'tomorrow', '2026-10-20T23:00:00Z', 20261020):
            with self.subTest(day=day):
                self.assertEqual(self.move(doc_id, day).status_code, 400)
        self.assertEqual(self.workouts()[doc_id], before)
        for status in ('in progress', 'done'):
            self.save({'docId': doc_id, 'status': status, 'log': tick(before['exercises'])})
            r = self.move(doc_id, '2026-10-20')
            self.assertEqual((r.status_code, r.json()), (409, {'ok': False, 'error': 'not planned', 'status': status}))
            self.assertEqual(self.workouts()[doc_id]['assignedFor'], before['assignedFor'])

    def test_move_to_a_day_with_a_workout_keeps_both(self):
        first, other = self.plan(), self.plan(now=NOW + timedelta(minutes=5))
        self.assertNotEqual(first, other)
        self.move(other, '2026-10-20')
        there = self.workouts()[other]
        self.assertEqual(self.move(first, '2026-10-20').status_code, 200)
        after = self.workouts()
        self.assertEqual(after[other], there)
        self.assertEqual({w['assignedFor'] for w in after.values()}, {'2026-10-20'})
        self.assertEqual(len(after), 2)

    def test_a_note_on_an_old_done_workout_keeps_its_times(self):
        doc_id = self.plan()
        log = [{**x, 'note': ''} for x in self.workouts()[doc_id]['exercises']]
        self.save({'docId': doc_id, 'status': 'done', 'finishedAt': '2026-10-08T15:00:00.000Z', 'log': tick(log)})
        self.conn.execute("UPDATE training.workouts SET started_at = NULL WHERE doc_id = %s", [doc_id])  # as imported
        log[0]['note'] = 'me no like'
        self.save({'docId': doc_id, 'status': 'done', 'log': log})
        w = self.workouts()[doc_id]
        self.assertEqual(w['log'][0]['note'], 'me no like')
        self.assertNotIn('startedAt', w)
        self.assertEqual(w['finishedAt'], '2026-10-08T15:00:00.000Z')

    def test_add_remove_and_clear_sets(self):
        doc_id = self.plan()
        log = self.workouts()[doc_id]['exercises']
        mine = {'exId': 'u-7', 'name': 'Plank', 'timed': True, 'sets': [{'lbs': '', 'reps': 60, 'done': True}]}
        log = tick(log) + [mine]
        log[1]['removed'] = True                     # took the plan's leg curl out
        log[2]['sets'] = log[2]['sets'][:1]          # calf raise: one set fewer (a swap does this)
        log[0]['sets'].append({'lbs': 135, 'reps': 5, 'done': True})   # + Add Set
        self.save({'docId': doc_id, 'status': 'in progress', 'log': log})
        w = self.workouts()[doc_id]
        self.assertEqual([(x['exId'], x.get('removed', False), len(x['sets'])) for x in w['log']],
                         [('x1', False, 4), ('x2', True, 2), ('x3', False, 2), ('u-7', False, 1)])
        self.assertEqual({k: v for k, v in w['log'][3].items() if k != 'id'},
                         {'exId': 'u-7', 'name': 'Plank', 'timed': True, 'sets': [{'lbs': '', 'reps': 60, 'done': True}]})
        self.assertNotIn('u-7', [x['exId'] for x in w['exercises']])  # the user's own isn't in the plan
        # The tracker drops a user's own exercise from its list when it's deleted: marked removed, its sets kept.
        self.save({'docId': doc_id, 'log': log[:3]})
        self.assertTrue(self.workouts()[doc_id]['log'][3]['removed'])

    def test_a_set_cleared_past_the_log_drops_out(self):
        doc_id = self.plan()
        log = self.workouts()[doc_id]['exercises']
        log[2]['sets'].append({'lbs': 10, 'reps': 15, 'done': True})
        self.save({'docId': doc_id, 'status': 'in progress', 'log': log})
        self.assertEqual(len(self.workouts()[doc_id]['log'][2]['sets']), 3)
        log[2]['sets'].pop()
        self.save({'docId': doc_id, 'log': log})
        self.assertEqual(len(self.workouts()[doc_id]['log'][2]['sets']), 2)

    def test_coach_changes_show_as_a_new_plan_version(self):
        doc_id = self.plan()
        log = self.workouts()[doc_id]['exercises']
        self.save({'docId': doc_id, 'status': 'in progress', 'log': tick(log)})
        before = self.workouts()[doc_id].get('changes', 0)
        self.assertTrue(wilo_data.change(self.conn, UID, *self.drop_calves(doc_id), True, NOW)['ok'])
        w = self.workouts()[doc_id]
        self.assertEqual(w['changes'], before + 1)  # the tracker merges the new plan in when this grows
        self.assertEqual(w.get('logBase', 0), before)  # ... past what its log has seen (its last save)
        self.assertEqual([x['exId'] for x in w['exercises']], ['x1', 'x2'])
        self.assertTrue(w['log'][0]['sets'][0]['done'])  # what was logged stays
        self.save({'docId': doc_id, 'log': tick(log, i=1)})
        self.assertEqual(self.workouts()[doc_id]['logBase'], before + 1)

    def test_a_save_built_on_an_older_copy_is_refused(self):
        # #302: the web saved a day-old draft over a finished workout; the phone did the same stepping through days.
        doc_id = self.plan()
        w = self.workouts()[doc_id]
        log = [{**x, 'note': ''} for x in w['exercises']]
        first = self.save({'docId': doc_id, 'status': 'in progress', 'log': tick(log, lbs=140),
                           'baseUpdatedAt': w.get('updatedAt')})
        self.assertEqual(first.status_code, 200, first.text)
        base = first.json()['updatedAt']
        # Another device edits on top of that copy.
        self.assertEqual(self.save({'docId': doc_id, 'log': tick(log, lbs=190), 'baseUpdatedAt': base}).status_code, 200)
        # This one still holds the older copy: refused, nothing written, and the server's copy comes back.
        r = self.save({'docId': doc_id, 'status': 'done', 'log': tick(log, lbs=140), 'baseUpdatedAt': base})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()['error'], 'stale')
        now = self.workouts()[doc_id]
        self.assertEqual(r.json()['workout'], now)  # same shape as an entry of /tracker/workouts
        self.assertEqual((now['status'], now['log'][0]['sets'][0]['lbs']), ('in progress', 190))
        # Rebased on that copy, it goes through. A base in another format is compared as an instant.
        other_format = now['updatedAt'].replace('Z', '+00:00')
        self.assertEqual(self.save({'docId': doc_id, 'status': 'done', 'baseUpdatedAt': other_format}).status_code, 200)
        # Older clients (no baseUpdatedAt) are still accepted; a base that can't be read is refused.
        self.assertEqual(self.save({'docId': doc_id, 'rating': 'great'}).status_code, 200)
        self.assertEqual(self.save({'docId': doc_id, 'rating': 'ok', 'baseUpdatedAt': 'yesterday'}).status_code, 409)

    def test_a_workout_with_no_plan_is_made_on_its_first_save(self):
        log = [{'exId': 'u-1', 'name': 'Pushups', 'sets': [{'lbs': '', 'reps': 20, 'done': True}]}]
        self.assertEqual(self.save({'docId': 'new-1', 'status': 'done'}).status_code, 404)  # no log: nothing to make
        self.save({'docId': 'new-1', 'name': 'Quick one', 'assignedFor': '2026-10-09', 'status': 'done', 'log': log})
        w = self.workouts()['new-1']
        self.assertEqual((w['name'], w['assignedFor'], w['status'], w['exercises']), ('Quick one', '2026-10-09', 'done', []))
        self.assertEqual(w['log'][0]['sets'], [{'lbs': '', 'reps': 20, 'done': True}])

    def test_uid_isolation(self):
        theirs = self.plan(OTHER)
        self.assertEqual(self.workouts(), {})
        self.assertEqual(list(self.workouts('other-token')), [theirs])
        log = self.workouts('other-token')[theirs]['exercises']
        before = self.conn.execute('SELECT count(*) FROM training.edits').fetchone()[0]
        self.assertEqual(self.save({'docId': theirs, 'status': 'done'}).status_code, 404)
        self.assertEqual(self.save({'docId': theirs, 'rating': 'bad'}).status_code, 404)
        # Saving a log under their doc id makes a workout of my own; theirs is untouched.
        self.save({'docId': theirs, 'status': 'in progress', 'log': tick(log)})
        self.assertEqual(self.workouts('other-token')[theirs]['status'], 'planned')
        self.assertEqual(self.conn.execute(
            'SELECT count(*) FROM training.edits e JOIN training.workouts w ON w.id = e.workout_id WHERE w.uid = %s',
            [OTHER]).fetchone()[0], before)
        self.assertEqual(self.workouts()[theirs]['exercises'], [])
        self.assertEqual(self.http.get('/tracker/records', headers=self.h('other-token')).json(), {'exercises': {}})

    def test_records_leave_out_the_workout_on_screen(self):
        old, today = self.plan(), self.plan(now=NOW.replace(hour=12))
        log = self.workouts()[old]['exercises']
        self.save({'docId': old, 'status': 'done', 'log': tick(log, lbs=135, reps=5)})
        self.save({'docId': today, 'status': 'in progress', 'log': tick(log, lbs=145, reps=5)})
        rec = lambda q='': self.http.get('/tracker/records' + q, headers=self.h()).json()['exercises']
        self.assertEqual(rec(f'?exclude={today}'), {'squat|': [{'lbs': 135, 'reps': 5}]})
        self.assertEqual(rec(), {'squat|': [{'lbs': 145, 'reps': 5}]})


class NotifyTest(ServerTestCase):
    def listener(self):
        conn = psycopg.connect(URL, autocommit=True)
        conn.execute('LISTEN wilo_workouts')
        self.addCleanup(conn.close)
        return lambda: [n.payload for n in conn.notifies(timeout=0.5, stop_after=10)]

    def test_every_change_notifies_its_owner_once_per_transaction(self):
        heard = self.listener()
        doc_id = self.plan()
        self.assertEqual(heard(), [UID])  # one notice for the whole plan, not one per row
        theirs = self.plan(OTHER)
        self.assertEqual(heard(), [OTHER])
        self.save({'docId': doc_id, 'status': 'in progress', 'log': self.workouts()[doc_id]['exercises']})
        self.assertEqual(heard(), [UID])
        wilo_data.delete_workout(self.conn, OTHER, self.drop_calves(theirs, OTHER)[0], True)
        self.assertEqual(heard(), [OTHER])

    def test_hub_fans_out_per_user(self):
        hub = tracker_api.Hub()

        async def go():
            hub.task = asyncio.get_running_loop().create_future()  # stands in for the LISTEN task
            mine, mine2, theirs = hub.subscribe(UID), hub.subscribe(UID), hub.subscribe(OTHER)
            hub.publish(UID)
            hub.publish(UID)  # coalesced: one reload is enough
            self.assertEqual((mine.qsize(), mine2.qsize(), theirs.qsize()), (1, 1, 0))
            hub.unsubscribe(UID, mine)
            hub.unsubscribe(UID, mine2)
            self.assertEqual(list(hub.subs), [OTHER])
            hub.publish()
            self.assertEqual(theirs.qsize(), 1)
        asyncio.run(go())

    def test_event_stream_says_changed_when_the_coach_writes(self):
        """The real stream, through the ASGI app (TestClient would wait for it to end): open, one "changed" once
        the hub listens, another after a write by the coach, nothing for someone else's write."""
        doc_id = self.plan()
        app = srv.make_server().streamable_http_app()

        async def go():
            sent, closed = asyncio.Queue(), asyncio.Event()
            scope = {'type': 'http', 'method': 'GET', 'path': '/tracker/events', 'raw_path': b'/tracker/events',
                     'query_string': b'', 'headers': [(b'authorization', b'Bearer my-token'), (b'origin', TRACKER.encode())],
                     'scheme': 'http', 'server': ('test', 80), 'client': ('test', 1), 'root_path': '',
                     'http_version': '1.1', 'asgi': {'version': '3.0'}}

            async def receive():
                await closed.wait()
                return {'type': 'http.disconnect'}

            async def send(m):
                await sent.put(m)

            async def body():
                while True:
                    m = await asyncio.wait_for(sent.get(), 5)
                    if m['type'] == 'http.response.body' and m.get('body'):
                        return m['body'].decode()

            task = asyncio.create_task(app(scope, receive, send))
            start = await asyncio.wait_for(sent.get(), 5)
            self.assertEqual(start['status'], 200)
            self.assertIn((b'content-type', b'text/event-stream; charset=utf-8'), start['headers'])
            self.assertEqual(await body(), ': open\n\n')
            self.assertEqual(await body(), 'data: changed\n\n')  # the hub is listening
            await asyncio.to_thread(self.plan, OTHER)
            await asyncio.to_thread(wilo_data.change, self.conn, UID, *self.drop_calves(doc_id), True, NOW)
            self.assertEqual(await body(), 'data: changed\n\n')
            self.assertTrue(sent.empty())
            closed.set()
            await asyncio.wait_for(task, 5)
            self.assertEqual(tracker_api.HUB.subs, {})
            tracker_api.HUB.task.cancel()

        asyncio.run(go())


class ChatOnPostgresTest(ServerTestCase):
    def post(self, body, token='my-token'):
        return self.http.post('/chat', json=body, headers=self.h(token))

    def test_threads_turns_calls_and_replay(self):
        chat._client = FakeClaude(message('tool_use', text('Checking.'), tool_use('recent_workouts', {})),
                                  message('end_turn', text('Nothing yet.')))
        r = self.post({'message': 'how am I doing?'}).json()
        chat_id = r['chatId']
        self.assertEqual(r['reply'], 'Nothing yet.')
        thread_uid, ctx = self.conn.execute('SELECT uid, context FROM traces.threads WHERE id = %s', [chat_id]).fetchone()
        self.assertEqual(thread_uid, UID)
        self.assertIn('Today is', ctx)
        turn = self.conn.execute('SELECT uid, user_text, latency_ms IS NOT NULL, jsonb_array_length(messages) '
                                 'FROM traces.turns').fetchone()
        self.assertEqual(turn, (UID, 'how am I doing?', True, 4))
        calls = self.conn.execute('SELECT seq, finish_reason, input_tokens, cost_usd > 0 FROM traces.llm_calls '
                                  'ORDER BY seq').fetchall()
        self.assertEqual(calls, [(0, 'tool_use', 10, True), (1, 'end_turn', 10, True)])
        self.assertEqual(self.conn.execute('SELECT tool_name, error FROM traces.tool_calls').fetchall(),
                         [('recent_workouts', None)])
        second = FakeClaude(message('end_turn', text('Sure.')))
        chat._client = second
        self.post({'message': 'thanks', 'chatId': chat_id})
        first_turn = json.loads(json.dumps(self.conn.execute('SELECT messages FROM traces.turns ORDER BY id LIMIT 1').fetchone()[0]))
        self.assertEqual(second.requests[0]['messages'][:4], first_turn)  # replayed as stored
        self.assertEqual(second.requests[0]['system'][1]['text'], ctx)  # the context is frozen with the chat
        # Someone else's chat is not found; the owner can rate it, once, and add a note later.
        self.assertEqual(self.post({'message': 'hi', 'chatId': chat_id}, token='other-token').status_code, 404)
        rate = lambda body, token='my-token': self.http.post('/chat/feedback', json=body, headers=self.h(token))
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'fine', 'note': ' knew my week '}).status_code, 200)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'good'}).status_code, 200)
        self.assertEqual(rate({'chatId': chat_id, 'rating': 'bad'}, token='other-token').status_code, 404)
        self.assertEqual(self.conn.execute('SELECT uid, rating, note FROM traces.feedback').fetchall(),
                         [(UID, 'good', 'knew my week')])

    def test_an_edit_in_a_chat_names_its_thread_and_turn(self):
        wid, ops = self.drop_calves(self.plan())
        chat._client = FakeClaude(
            message('tool_use', tool_use('change_workout', {'workout_id': wid, 'ops': ops, 'write': True})),
            message('end_turn', text('Took the calf raises out.')))
        chat_id = self.post({'message': 'no calves today'}).json()['chatId']
        turn_id = self.conn.execute('SELECT id FROM traces.turns').fetchone()[0]
        self.assertEqual(self.conn.execute("SELECT DISTINCT chat_thread_id, chat_turn FROM training.edits "
                                           "WHERE reason = 'change_workout'").fetchall(), [(chat_id, turn_id)])
        self.assertEqual(self.conn.execute("SELECT DISTINCT chat_thread_id FROM training.edits "
                                           "WHERE reason = 'assign_workout'").fetchall(), [(None,)])

    def test_refusal_stores_no_messages_and_an_idle_chat_starts_fresh(self):
        chat._client = FakeClaude(message('refusal'))
        chat_id = self.post({'message': 'x'}).json()['chatId']
        self.assertEqual(self.conn.execute('SELECT messages, error FROM traces.turns').fetchall(), [(None, 'refusal')])
        self.conn.execute("UPDATE traces.turns SET at = at - interval '2 hours'")
        self.conn.execute("UPDATE traces.threads SET created_at = created_at - interval '2 hours'")
        nxt = FakeClaude(message('end_turn', text('Hi again.')))
        chat._client = nxt
        self.assertNotEqual(self.post({'message': 'back', 'chatId': chat_id}).json()['chatId'], chat_id)
        self.assertEqual(nxt.requests[0]['messages'], [{'role': 'user', 'content': 'back'}])

    def test_spend_and_daily_caps(self):
        saved = chat.SPEND_LIMIT, chat.DAILY_LIMIT, chat.uncapped_uids
        chat.uncapped_uids = lambda: set()
        try:
            chat.SPEND_LIMIT = 1e-6
            chat._client = FakeClaude(message('end_turn', text('hi')))
            self.assertEqual(self.post({'message': 'one'}).status_code, 200)
            self.assertEqual(self.post({'message': 'two'}).status_code, 402)  # spend = sum(llm_calls.cost_usd)
            chat.SPEND_LIMIT, chat.DAILY_LIMIT = 100, 2
            chat._client = FakeClaude(message('end_turn', text('a')), message('end_turn', text('b')))
            self.assertEqual(self.post({'message': 'two'}).status_code, 200)
            self.assertEqual(self.post({'message': 'three'}).status_code, 429)  # two turns today
            self.assertEqual(len(chat._client.requests), 1)
        finally:
            chat.SPEND_LIMIT, chat.DAILY_LIMIT, chat.uncapped_uids = saved


class DeleteAccountTest(ServerTestCase):
    """POST /account/delete (App Store 5.1.1(v)): the signed-in user's rows go, everyone else's stay."""

    def count(self, uid):
        return {t: self.conn.execute(f'SELECT count(*) FROM {t} WHERE uid = %s', [uid]).fetchone()[0]
                for t in wilo_data.ACCOUNT_TABLES}

    def test_deletes_only_the_callers_data(self):
        mine, theirs = self.plan(UID), self.plan(OTHER)
        self.save({'docId': theirs, 'log': tick([{**x, 'note': ''} for x in self.workouts('other-token')[theirs]['exercises']])}, 'other-token')
        self.assertGreater(sum(self.count(OTHER).values()), 0)
        before = self.count(UID)
        r = self.http.post('/account/delete', headers=self.h('other-token'))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sum(self.count(OTHER).values()), 0)
        self.assertEqual(self.count(UID), before)
        self.assertIn(mine, self.workouts())
        self.assertEqual(self.workouts('other-token'), {})

    def test_owner_is_refused_and_keeps_everything(self):
        doc_id = self.plan(UID)
        saved = wilo_data.CONFIG['uid']
        wilo_data.CONFIG['uid'] = UID
        try:
            r = self.http.post('/account/delete', headers=self.h())
        finally:
            wilo_data.CONFIG['uid'] = saved
        self.assertEqual(r.status_code, 403)
        self.assertIn(doc_id, self.workouts())

    def test_needs_sign_in(self):
        self.assertEqual(self.http.post('/account/delete', headers=self.h('forged')).status_code, 401)

if __name__ == '__main__':
    import unittest
    unittest.main()
