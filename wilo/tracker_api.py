"""
The tracker's API (#241): with WILO_DATABASE_URL set, fe/index.html (through fe/store.js) reads and writes its
workouts here instead of in Firestore. Same server as /chat, same sign-in check (the Firebase ID token) and CORS.
Whose data: the uid in the token, never the request. Open to every signed-in account, like the tracker itself.

    GET  /tracker/config               {"postgres": bool}: where the tracker keeps workouts (no sign-in)
    GET  /tracker/workouts             {"workouts": [{docId, ...doc}]}: every workout, as wilo/data.py builds it
    POST /tracker/save                 {docId, status?, log?, rating?, finishedAt?, name?, assignedFor?}
                                    →  {"ok": true}; 404 for a doc id the user doesn't have, unless it has a log
                                       (a workout logged with no plan: made then). wilo/data.py save_log
    GET  /tracker/records?exclude=id   {"exercises": {record_key: [{lbs, reps}]}}: what the Finish card's PRs
                                       compare against, without the workout on screen
    POST /tracker/shortcut-key         {"key": "wilo_..."}: a new key for the iPhone Shortcut (#276), replacing the
                                       old one; shown once, only its hash is kept
    POST /shortcut/next-set            the Shortcut, with Authorization: Bearer wilo_... (not a Google token): checks
                                       today's next set → {"text": "✓ Squat 225×5 (set 2/5). Next: ..."}; GET only
                                       says what's next. docs/iphone-shortcut.md
    POST /account/delete               {"ok": true}: deletes the account and all its data (App Store), the owner's
                                       refused (403). wilo/data.py delete_account
    GET  /tracker/events               server-sent events: "data: changed" whenever the user's workouts change,
                                       ": ping" every PING seconds so proxies keep it open

Live updates: every write to a user's workouts (the tracker, the coach, anyone) sends NOTIFY wilo_workouts with
their uid (a trigger, migrations/006). One LISTEN connection per server process (Hub, started by the first stream)
passes it to that user's open /tracker/events streams; the tracker refetches the list. Each time that connection
(re)starts, every stream gets one "changed", since notices sent before are lost. Off Postgres, everything but config
is 409.

Database work runs in a worker thread (srv.store() gives each thread its own connection), so a slow query never
stalls the event streams.
"""

import asyncio
import os
from datetime import datetime, timezone

import anyio

from wilo import data as wilo_data

PING = 25  # seconds between keep-alive comments on an event stream
RETRY = 5  # seconds before the LISTEN connection tries again


class Hub:
    """uid -> the queues of that user's open event streams, fed by one LISTEN wilo_workouts connection."""

    def __init__(self):
        self.subs, self.task = {}, None

    def subscribe(self, uid):
        q = asyncio.Queue(maxsize=1)  # one pending "changed" is enough: the tracker refetches everything
        self.subs.setdefault(uid, set()).add(q)
        if self.task is None or self.task.done() or self.task.get_loop() is not asyncio.get_running_loop():
            self.task = asyncio.get_running_loop().create_task(self.listen())
        return q

    def unsubscribe(self, uid, q):
        self.subs.get(uid, set()).discard(q)
        if not self.subs.get(uid):
            self.subs.pop(uid, None)

    def publish(self, uid=None):
        """Tell uid's streams (every stream if None) that the workouts changed."""
        for q in [q for u, qs in self.subs.items() if uid in (None, u) for q in qs]:
            if q.empty():
                q.put_nowait('changed')

    async def listen(self):
        import psycopg
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(os.environ['WILO_DATABASE_URL'], autocommit=True) as conn:
                    await conn.execute('LISTEN wilo_workouts')
                    self.publish()  # anything sent before we listened (or while we were away) is lost: reload all
                    async for n in conn.notifies():
                        self.publish(n.payload)
            except Exception as err:
                print(f'tracker: LISTEN dropped ({err!r}); again in {RETRY}s', flush=True)
            await asyncio.sleep(RETRY)


HUB = Hub()


SHORTCUT_SIGN_IN = "Sign in again: make a new shortcut key in Wilo's ⋯ menu"


def postgres():
    return bool(os.environ.get('WILO_DATABASE_URL'))


def add_tracker_routes(s):
    from starlette.responses import JSONResponse, Response, StreamingResponse
    from wilo import chat, mcp_server as srv

    def route(path, method):
        """A signed-in tracker route on Postgres: handler(request, uid, headers) -> a response."""
        def wrap(handler):
            @s.custom_route(path, methods=[method, 'OPTIONS'])
            async def endpoint(request):
                headers = chat.cors(request)
                if request.method == 'OPTIONS':
                    return Response(status_code=204, headers=headers)
                uid = chat.verified_uid(request)
                if uid is None:
                    return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
                if not postgres():
                    return JSONResponse({'error': 'the tracker uses Firestore'}, status_code=409, headers=headers)
                return await handler(request, uid, headers)
            return endpoint
        return wrap

    def in_thread(fn, *args):
        return anyio.to_thread.run_sync(lambda: fn(srv.store(), *args))

    @s.custom_route('/tracker/config', methods=['GET', 'OPTIONS'])
    async def config(request):
        headers = chat.cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        return JSONResponse({'postgres': postgres()}, headers=headers)

    @route('/tracker/workouts', 'GET')
    async def workouts(request, uid, headers):
        return JSONResponse({'workouts': await in_thread(wilo_data.tracker_workouts, uid)}, headers=headers)

    @route('/tracker/save', 'POST')
    async def save(request, uid, headers):
        try:
            body = await request.json()
            assert isinstance(body, dict) and isinstance(body.get('docId'), str) and 0 < len(body['docId']) <= 128
        except Exception:
            return JSONResponse({'error': 'send {"docId", "status"?, "log"?, "rating"?, "finishedAt"?}'},
                                status_code=400, headers=headers)
        out = await in_thread(wilo_data.save_log, uid, body['docId'], body, datetime.now(timezone.utc))
        if out['ok']:
            return JSONResponse(out, headers=headers)
        return JSONResponse(out, status_code=404 if out['error'] == 'not found' else 400, headers=headers)

    @route('/tracker/shortcut-key', 'POST')
    async def shortcut_key(request, uid, headers):
        key = await in_thread(wilo_data.new_shortcut_key, uid, datetime.now(timezone.utc))
        return JSONResponse({'key': key}, headers={**headers, 'Cache-Control': 'no-store'})

    async def shortcut(request, write):
        """The iPhone Shortcut (#276): its key in Authorization: Bearer wilo_..., no Google sign-in, no CORS (it
        isn't a browser). {"text": ...} either way, so the Shortcut can show or say it."""
        if not postgres():
            return JSONResponse({'text': 'The Shortcut needs Wilo on Postgres'}, status_code=409)
        key = request.headers.get('authorization', '').removeprefix('Bearer ').strip()
        now = datetime.now(timezone.utc)
        uid = await in_thread(wilo_data.shortcut_uid, key, now)
        if uid is None:
            return JSONResponse({'text': SHORTCUT_SIGN_IN}, status_code=401)
        return JSONResponse(await in_thread(wilo_data.next_set, uid, srv._today(), now, write))

    @s.custom_route('/shortcut/next-set', methods=['GET', 'POST'])
    async def next_set(request):
        return await shortcut(request, request.method == 'POST')

    @route('/account/delete', 'POST')
    async def delete_account(request, uid, headers):
        """Delete the account and everything stored for it (App Store guideline 5.1.1(v)): Postgres, their files
        on B2, Firestore, then the Firebase sign-in itself. The owner's account is refused (403)."""
        try:
            await in_thread(wilo_data.delete_account, uid)
            from wilo import media
            await anyio.to_thread.run_sync(media.delete_user_files, uid)
            db = srv.db()
            if db is not None:
                await anyio.to_thread.run_sync(wilo_data.delete_account_firestore, db, uid)
                from firebase_admin import auth as firebase_auth
                await anyio.to_thread.run_sync(firebase_auth.delete_user, uid)
        except PermissionError as err:
            return JSONResponse({'error': str(err)}, status_code=403, headers=headers)
        HUB.publish(uid)
        return JSONResponse({'ok': True}, headers=headers)

    @route('/tracker/records', 'GET')
    async def records(request, uid, headers):
        exclude = request.query_params.get('exclude')
        return JSONResponse({'exercises': await in_thread(wilo_data.records_from_history, uid, exclude)},
                            headers=headers)

    @route('/tracker/events', 'GET')
    async def events(request, uid, headers):
        q = HUB.subscribe(uid)

        async def stream():
            try:
                yield ': open\n\n'
                while True:
                    try:
                        await asyncio.wait_for(q.get(), PING)
                        yield 'data: changed\n\n'
                    except asyncio.TimeoutError:
                        yield ': ping\n\n'
            finally:
                HUB.unsubscribe(uid, q)

        return StreamingResponse(stream(), media_type='text/event-stream',
                                 headers={**headers, 'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
