"""
WILO MCP server (local, stdio). Exposes wilo.data as tools so Claude can
read and write the user's workouts in users/{uid}/workouts (#126).

Registered in Claude Code as `wilo`:
    claude mcp add wilo -s local -- /home/thom/wilo/.venv/bin/python -m wilo.mcp_server

Over HTTP (local test of the remote transport; localhost only):
    .venv/bin/python -m wilo.mcp_server --http [--port 8000]          → http://127.0.0.1:8000/mcp, no sign-in
    .venv/bin/python -m wilo.mcp_server --http --auth [--port 8000]   → with sign-in (OAuth + Firebase login, wilo/auth.py)

Same config and key as the script (config/wilo.json; GOOGLE_APPLICATION_CREDENTIALS overrides). With
WILO_DATABASE_URL set, workouts and the profile are read and written in that Postgres instead (#241, store()), and so
are the chat's records (wilo/chat.py) and the tracker's workouts (/tracker, wilo/tracker_api.py).
Workout and profile writes (assign_workout, change_workout, reopen_workout, update_profile) are dry runs unless write=True.
Todo, day and event writes save immediately.
"""

import html
import os
import re
import sys
import threading
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer

from wilo import data as wilo_data

# Run as `python -m wilo.mcp_server`, this file is __main__; register it under its real name too, so wilo/chat.py's
# import gets this same module (one server, one CHAT_UID) instead of loading a second copy.
if __name__ == '__main__':
    sys.modules.setdefault('wilo.mcp_server', sys.modules[__name__])

HERE = Path(__file__).resolve().parent

# Coaching instructions live only in coach.md (served by coaching_method); this and the tool descriptions say
# what the tools do, not how to coach.
INSTRUCTIONS = "The user's WILO workout data. Call coaching_method first: it returns the coaching method (coach.md)."
AUTH = False  # set when serving with sign-in; then current_uid() comes only from the token
CHAT_UID = ContextVar('chat_uid', default=None)  # set by /chat (wilo/chat.py) after it verifies the Firebase ID token
_db = None
_local = threading.local()  # one Postgres connection per thread: sync tools run in worker threads
TZ = ZoneInfo(os.environ.get('WILO_TZ', 'America/Toronto'))  # the user's day, same as the chat's (wilo/chat.py)


def _today():
    return datetime.now(TZ).date().isoformat()


def db():
    """Firestore: days, events, todos, sign-in (OAuth docs; it also sets up the Firebase app the ID token checks
    need). Workouts, the profile, the chat's own docs and exercise demos too, unless store() says Postgres."""
    global _db
    _db = _db or wilo_data.connect()
    return _db


def store():
    """Where workouts, the coaching profile and the chat's own records live: Postgres when WILO_DATABASE_URL is set
    (#241), else Firestore. A connection per thread (a transaction on a shared one would take in another thread's
    statements), made again if it drops."""
    if not os.environ.get('WILO_DATABASE_URL'):
        return db()
    conn = getattr(_local, 'pg', None)
    if conn is None or conn.closed or conn.broken:
        conn = _local.pg = wilo_data.connect_pg()
    return conn


def current_uid():
    """Whose data the tools act on. With sign-in, the signed-in user's token (never config). Without it (stdio,
    or local --http), the user in config/wilo.json. In the tracker's chat, the uid /chat verified.
    Never a tool argument: Claude doesn't choose whose data to read."""
    if uid := CHAT_UID.get():
        return uid
    if AUTH:
        token = get_access_token()
        if not token or not token.subject:
            raise PermissionError('not signed in')
        return token.subject
    return wilo_data.CONFIG['uid']


def coaching_method() -> dict[str, Any]:
    """The coaching method (coach.md): how to coach with these tools. Call it first."""
    return {'method': (HERE / 'coach.md').read_text()}


def get_profile() -> dict[str, Any]:
    """The user's coaching profile: preferences (what they like and don't), limitations (injuries, pain, what to
    avoid), plan (their current split, schedule, goals) and coach notes. A new user has none yet (exists=false)."""
    return wilo_data.profile(store(), current_uid())


def update_profile(preferences: str | None = None, limitations: str | None = None, plan: str | None = None,
                   notes: str | None = None, write: bool = False) -> dict[str, Any]:
    """Edit the user's coaching profile. Each section is free text; pass the full new text of the sections you
    change (read get_profile first and keep what's still true), '' to empty one; sections left out stay as they
    are. Returns the changes. Dry run unless write=True."""
    sections = {'preferences': preferences, 'limitations': limitations, 'plan': plan, 'notes': notes}
    edits = {k: v for k, v in sections.items() if v is not None}
    return wilo_data.update_profile(store(), current_uid(), edits, write, datetime.now(timezone.utc))


def workout_schema() -> dict[str, Any]:
    """The JSON Schema for workouts: the stored doc (plan, diffs, exercises, log), plannedWorkout (what
    assign_workout takes), exercises and sets, and the ops change_workout takes."""
    return wilo_data.SCHEMA


def recent_workouts(status: Literal['planned', 'in progress', 'done'] | None = None, limit: int = 5) -> dict[str, Any]:
    """The user's workouts (at most 7), optionally only one status. planned: earliest day first (today's is first
    unless an earlier one was skipped); otherwise newest first. Each has status, date (YYYY-MM-DD), the plan as it is
    now (exercises, each with an exId; not for done ones) and the log (what the user did: sets with done are logged;
    status 'in progress' while they train, 'done' after Finish). Trimmed: null, empty or false fields are left out
    (a set without done wasn't done). get_workout returns the whole doc."""
    return {'workouts': wilo_data.recent(store(), current_uid(), status, limit)}


def current_workout() -> dict[str, Any]:
    """The workout the user is on: the one in progress, else today's plan (else it says what's planned next). Text, one
    line per exercise: exId, name, the plan as it is now and the sets done so far (reps@lbs; s = seconds; 3×10 = three
    sets of 10; a blank weight is left out). The exIds are the ones change_workout takes."""
    return {'workout': wilo_data.current(store(), current_uid(), _today())}


def training_summary(days: int = 14) -> dict[str, Any]:
    """Recent training as text, at most 28 days: one line per workout, newest first, with the sets done (reps@lbs;
    s = seconds; 3×10 = three sets of 10; a blank weight is left out), the user's notes and what wasn't done; then the
    workouts planned from today on. recent_workouts and get_workout have the full detail."""
    return {'summary': wilo_data.summary(store(), current_uid(), _today(), days)}


def get_workout(doc_id: str) -> dict[str, Any]:
    """One whole workout by its doc ID: the plan as first written, the coach's diffs, the plan as it is now
    (exercises, each with an exId), the log and the status."""
    return wilo_data.get(store(), current_uid(), doc_id)


def exercise_history(name: str, limit: int = 5) -> dict[str, Any]:
    """Past sets for an exercise, newest first. Loose match on the name (case, spacing, punctuation,
    plurals, word order), so 'push up' finds 'Pushups'. For synonyms, check exercise_names first."""
    return {'history': wilo_data.history(store(), current_uid(), name, limit)}


def exercise_names() -> dict[str, Any]:
    """Every distinct exercise name the user has logged, with how often and when last done.
    Names are free text, so the same exercise can appear under several names."""
    return {'names': wilo_data.names(store(), current_uid())}


def assign_workout(workout: dict[str, Any], write: bool = False) -> dict[str, Any]:
    """Plan a new workout: {name, assignedFor (the date it's for, e.g. '2026-10-08'), exercises}. Validated
    against workout_schema (plannedWorkout). Each exercise gets an exId. Returns the docId and the exercises'
    exIds and order, not the whole workout. Dry run unless write=True."""
    return wilo_data.assign(store(), current_uid(), workout, write, datetime.now(timezone.utc))


def change_workout(doc_id: str, ops: list[dict[str, Any]], write: bool = False) -> dict[str, Any]:
    """Change a planned or in-progress workout's plan with one diff: a list of ops, naming exercises by exId.
    Ops: add (exercise, optional at), remove (exId), replace (exId, exercise), move (exId, to),
    set (exId, fields: name/cue/timed/custom_name/sets), workout (name and/or assignedFor).
    The user's logged sets are never touched; the tracker shows the change right away. Returns the plan's
    exercises (exId, name, number of sets) after the diff. Dry run unless write=True."""
    return wilo_data.change(store(), current_uid(), doc_id, ops, write, datetime.now(timezone.utc))


def reopen_workout(doc_id: str, write: bool = False) -> dict[str, Any]:
    """Reopen a finished workout: back to in progress, the same as tapping Done ✓ in the tracker. Its logged
    sets stay, and change_workout works on it again; the tracker shows it right away. Dry run unless write=True."""
    return wilo_data.reopen(store(), current_uid(), doc_id, write, datetime.now(timezone.utc))


def delete_workout(doc_id: str, write: bool = False) -> dict[str, Any]:
    """Delete a workout that holds no training: not done and no set logged. Workouts with logged sets are
    refused. Returns the deleted workout. Dry run unless write=True."""
    return wilo_data.delete_workout(store(), current_uid(), doc_id, write)


def list_todos(include_done: bool = False) -> dict[str, Any]:
    """The user's todos, open ones first: dated by due (earliest first), then undated. Each has a docId."""
    return {'todos': wilo_data.todos(db(), current_uid(), include_done)}


def add_todo(text: str, due: str | None = None, notes: str | None = None) -> dict[str, Any]:
    """Add a todo. due is free text, a date or a date and time (e.g. '2026-10-12' or '2026-10-12 19:00'),
    so timed todos double as a light agenda. Saves immediately (no dry run)."""
    return wilo_data.add_todo(db(), current_uid(), text, datetime.now(timezone.utc), due, notes)


def update_todo(doc_id: str, text: str | None = None, done: bool | None = None, due: str | None = None,
                notes: str | None = None) -> dict[str, Any]:
    """Change a todo: check it off (done=True), reopen it, edit text, due or notes. Leave a field out to keep it;
    pass '' to clear due or notes. Saves immediately (no dry run)."""
    changes = {'text': text, 'done': done, 'due': due, 'notes': notes}
    return wilo_data.update_todo(db(), current_uid(), doc_id, changes, datetime.now(timezone.utc))


def delete_todo(doc_id: str) -> dict[str, Any]:
    """Delete a todo for good. Prefer done=True for finished ones; delete only what the user wants gone."""
    return wilo_data.delete_todo(db(), current_uid(), doc_id)


def get_day(date: str | None = None) -> dict[str, Any]:
    """One day from the user's Day page (default today, in the user's timezone): grat (grateful for), strive
    (who they want to be today), watch (watch out for), wilos (what to get done today), notes (timestamped notes
    to their future self), score ("Wilos:<text>" or "Strive for:<text>" -> y / m (partly) / n), tomorrow (lines for
    the next morning) and retro. exists is False for a day with nothing written yet."""
    return wilo_data.get_day(db(), current_uid(), date or _today())


def recent_days(limit: int = 7) -> dict[str, Any]:
    """The user's latest days with anything written, newest first (fields as in get_day)."""
    return {'days': wilo_data.recent_days(db(), current_uid(), limit)}


def update_day(date: str | None = None, retro: str | None = None, grat: list[str] | None = None,
               strive: list[str] | None = None, watch: list[str] | None = None, wilos: list[str] | None = None,
               tomorrow: list[str] | None = None) -> dict[str, Any]:
    """Write to a day (default today). retro shows on the Day page's Night tab; '' clears it. A list replaces that
    whole list (send the full list, not just the new line). Leave a field out to keep it. The user's notes and
    scores are never changed. Saves immediately (no dry run); the page shows it the next time it loads."""
    changes = {'retro': retro, 'grat': grat, 'strive': strive, 'watch': watch, 'wilos': wilos, 'tomorrow': tomorrow}
    return wilo_data.update_day(db(), current_uid(), date or _today(), changes, datetime.now(timezone.utc))


def list_events(start: str | None = None, days: int = 7) -> dict[str, Any]:
    """The user's calendar: their events (appointments) from start (YYYY-MM-DD, default today in the user's
    timezone) for `days` days (at most 62), in order. Each has a docId, date, text, and optionally time (HH:MM,
    24 hour; none means all day) and notes."""
    return wilo_data.events(db(), current_uid(), start or _today(), days)


def add_event(date: str, text: str, time: str | None = None, notes: str | None = None) -> dict[str, Any]:
    """Add an event to the user's calendar. date is YYYY-MM-DD; time is HH:MM, 24 hour (leave out for all day);
    notes is free text (place, what to bring). Shows on the Week and Day pages. Saves immediately (no dry run)."""
    return wilo_data.add_event(db(), current_uid(), date, text, datetime.now(timezone.utc), time, notes)


def update_event(doc_id: str, date: str | None = None, time: str | None = None, text: str | None = None,
                 notes: str | None = None) -> dict[str, Any]:
    """Change an event: move it (date, time) or edit its text or notes. Leave a field out to keep it; pass '' to
    clear time (all day) or notes. Saves immediately (no dry run)."""
    changes = {'date': date, 'time': time, 'text': text, 'notes': notes}
    return wilo_data.update_event(db(), current_uid(), doc_id, changes, datetime.now(timezone.utc))


def delete_event(doc_id: str) -> dict[str, Any]:
    """Delete an event for good."""
    return wilo_data.delete_event(db(), current_uid(), doc_id)


TOOLS = [coaching_method, get_profile, update_profile, workout_schema, current_workout, training_summary, recent_workouts, get_workout, exercise_history, exercise_names,
         assign_workout, change_workout, reopen_workout, delete_workout, list_todos, add_todo, update_todo, delete_todo, get_day, recent_days, update_day,
         list_events, add_event, update_event, delete_event]


def make_server(provider=None, issuer=None):
    """The WILO MCP server, plus the tracker's /chat, /media, /tracker (its workouts on Postgres) and /billing. With a provider: OAuth sign-in (SDK endpoints) plus our Firebase login page."""
    kwargs = {}
    if provider:
        from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
        from wilo.auth import SCOPE
        kwargs = {'auth_server_provider': provider, 'auth': AuthSettings(
            issuer_url=issuer, resource_server_url=f'{issuer}/mcp', validate_token_resource=True, required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True))}
    s = MCPServer('wilo', instructions=INSTRUCTIONS, **kwargs)
    for fn in TOOLS:
        s.add_tool(fn)
    if provider:
        add_login_routes(s, provider)
    from wilo.chat import add_chat_routes
    add_chat_routes(s)
    from wilo.media import add_media_routes
    add_media_routes(s)
    from wilo.tracker_api import add_tracker_routes
    add_tracker_routes(s)
    from wilo.billing import add_billing_routes
    add_billing_routes(s)
    return s


def add_login_routes(s, provider):
    from starlette.responses import HTMLResponse, JSONResponse
    page = (HERE / 'login.html').read_text()

    @s.custom_route('/login', methods=['GET'])
    async def login(request):
        pending = request.query_params.get('request', '')
        host = re.fullmatch(r'[A-Za-z0-9_-]{20,}', pending) and provider.pending_redirect_host(pending)
        if not host:  # unknown/expired request: never echo it back into the page
            return HTMLResponse('<p>This sign-in link has expired. Start again from Claude.</p>', status_code=400)
        return HTMLResponse(page.replace('{{REDIRECT_HOST}}', html.escape(host)).replace('{{REQUEST}}', pending))

    @s.custom_route('/login/callback', methods=['POST'])
    async def login_callback(request):
        from firebase_admin import auth as firebase_auth
        try:
            body = await request.json()
            db()  # makes sure the Firebase app is initialised
            uid = firebase_auth.verify_id_token(body['idToken'])['uid']
            return JSONResponse({'redirect': provider.complete_login(body['request'], uid)})
        except Exception as err:  # bad token, expired request, malformed body
            return JSONResponse({'error': str(err)}, status_code=400)


server = make_server()


def main():
    global AUTH, server  # --auth switches the module-level server and current_uid() to sign-in mode
    import argparse
    p = argparse.ArgumentParser(description='WILO MCP server. Default: stdio (Claude Code launches it).')
    p.add_argument('--http', action='store_true', help='serve Streamable HTTP at http://127.0.0.1:PORT/mcp instead')
    p.add_argument('--port', type=int, default=int(os.environ.get('PORT', 8000)), help='default: $PORT (Cloud Run) or 8000')
    p.add_argument('--auth', action='store_true', help='with --http: require OAuth sign-in (Firebase Google login)')
    p.add_argument('--public-url', help='with --http --auth: public https:// address (e.g. on Cloud Run). '
                                        'Used as the OAuth issuer, and listens on all interfaces')
    args = p.parse_args()
    if args.auth and not args.http:
        p.error('--auth needs --http')
    if args.public_url is not None and not args.auth:
        p.error('--public-url needs --auth: the server is only ever exposed with sign-in on')
    if args.public_url is not None and not args.public_url.startswith('https://'):  # also catches an empty $PUBLIC_URL
        p.error('--public-url must be https://')
    if args.auth:
        from wilo.auth import Store, WiloAuthProvider
        AUTH = True
        # Locally: http://localhost (Firebase Auth allows localhost by default). Hosted: the public https:// address.
        issuer = args.public_url.rstrip('/') if args.public_url is not None else f'http://localhost:{args.port}'
        server = make_server(WiloAuthProvider(Store(db()), f'{issuer}/login', resource=f'{issuer}/mcp'), issuer)
    if args.http:
        # Public interfaces only behind sign-in (--public-url implies --auth); otherwise localhost only.
        host = '0.0.0.0' if args.public_url is not None else '127.0.0.1'
        server.run(transport='streamable-http', host=host, port=args.port)
    else:
        server.run()


if __name__ == '__main__':
    main()
