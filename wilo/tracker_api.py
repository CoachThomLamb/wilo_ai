"""
The tracker's API (#241): fe/index.html (through fe/store.js) reads and writes its workouts here, in Postgres
(WILO_DATABASE_URL). Same server as /chat, same sign-in check (the Firebase ID token) and CORS.
Whose data: the uid in the token, never the request. Open to every signed-in account, like the tracker itself.

    GET  /tracker/workouts             {"workouts": [{docId, ...doc}]}: every workout, as wilo/data.py builds it
    POST /tracker/save                 {docId, status?, log?, rating?, finishedAt?, name?, assignedFor?, baseUpdatedAt?}
                                    →  {"ok": true, "updatedAt"}; 404 for a doc id the user doesn't have, unless it has a log
                                       (a workout logged with no plan: made then); 409 {"error": "stale", "workout"}
                                       when it changed after baseUpdatedAt (#302). wilo/data.py save_log
    POST /tracker/move                 {docId, day: YYYY-MM-DD} -> {"ok": true, "assignedFor"}: a planned workout to another
                                       day; 404 not theirs, 409 {"error": "not planned", "status"} once started or
                                       done. wilo/data.py move
    GET  /tracker/records?exclude=id   {"exercises": {record_key: [{lbs, reps}]}}: what the Finish card's PRs
                                       compare against, without the workout on screen
    POST /account/delete               {"ok": true}: deletes the account and all its data (App Store), the owner's
                                       refused (403). wilo/data.py delete_account
    POST /tracker/flashback            {docId, log, today}: "this was you a month ago" lines for the Finish card
    GET  /tracker/events               server-sent events: "data: changed" whenever the user's workouts change,
                                       ": ping" every PING seconds so proxies keep it open

Live updates: every write to a user's workouts (the tracker, the coach, anyone) sends NOTIFY wilo_workouts with
their uid (a trigger, migrations/006). One LISTEN connection per server process (Hub, started by the first stream)
passes it to that user's open /tracker/events streams; the tracker refetches the list. Each time that connection
(re)starts, every stream gets one "changed", since notices sent before are lost.

Database work runs in a worker thread (srv.store() gives each thread its own connection), so a slow query never
stalls the event streams.
"""

import asyncio
import os
from datetime import date, datetime, timezone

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


def add_tracker_routes(s):
    from starlette.responses import JSONResponse, Response, StreamingResponse
    from wilo import chat, mcp_server as srv

    def route(path, method):
        """A signed-in tracker route: handler(request, uid, headers) -> a response."""
        def wrap(handler):
            @s.custom_route(path, methods=[method, 'OPTIONS'])
            async def endpoint(request):
                headers = chat.cors(request)
                if request.method == 'OPTIONS':
                    return Response(status_code=204, headers=headers)
                uid = chat.verified_uid(request)
                if uid is None:
                    return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
                return await handler(request, uid, headers)
            return endpoint
        return wrap

    def in_thread(fn, *args):
        return anyio.to_thread.run_sync(lambda: fn(srv.store(), *args))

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
        code = {'not found': 404, 'stale': 409}.get(out['error'], 400)
        return JSONResponse(out, status_code=code, headers=headers)

    @route('/tracker/move', 'POST')
    async def move(request, uid, headers):
        try:
            body = await request.json()
            assert isinstance(body, dict) and isinstance(body.get('docId'), str)
        except Exception:
            return JSONResponse({'error': 'send {"docId", "day": "YYYY-MM-DD"}'}, status_code=400, headers=headers)
        out = await in_thread(wilo_data.move, uid, body['docId'], body.get('day'))
        code = 200 if out['ok'] else {'not found': 404, 'not planned': 409}.get(out['error'], 400)
        return JSONResponse(out, status_code=code, headers=headers)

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

    @route('/tracker/flashback', 'POST')
    async def flashback(request, uid, headers):
        """The Finish card's "this was you a month ago": {docId, log, today: YYYY-MM-DD} -> {flashback: [...]}."""
        try:
            body = await request.json()
            assert isinstance(body.get('docId'), str) and isinstance(body.get('log'), list)
            today = date.fromisoformat(body['today'])
        except Exception:
            return JSONResponse({'error': 'send {"docId", "log", "today": "YYYY-MM-DD"}'}, status_code=400, headers=headers)
        out = await in_thread(wilo_data.flashback, uid, body['log'], body['docId'], today)
        return JSONResponse({'flashback': out}, headers=headers)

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
