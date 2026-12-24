"""
WILO MCP server (local, stdio). Exposes wilo.data as tools so Claude can
read and write the user's workouts (Postgres, #241).

Registered in Claude Code as `wilo`:
    claude mcp add wilo -s local -- /home/thom/wilo/.venv/bin/python -m wilo.mcp_server

Over HTTP (local test of the remote transport; localhost only):
    .venv/bin/python -m wilo.mcp_server --http [--port 8000]          → http://127.0.0.1:8000/mcp, no sign-in
    .venv/bin/python -m wilo.mcp_server --http --auth [--port 8000]   → with sign-in (OAuth + Firebase login, wilo/auth.py)

Same config and key as the script (config/wilo.json; GOOGLE_APPLICATION_CREDENTIALS overrides). Workouts, the
profile, the chat's records (wilo/chat.py) and the tracker's workouts (/tracker, wilo/tracker_api.py) live in the
Postgres at WILO_DATABASE_URL (#241, store()); days, events, todos and sign-in in Firestore (db()).
Workout and profile writes (assign_workout, change_workout, reopen_workout, delete_workout, update_profile) are dry runs
unless write=True.
Todo, day and event writes save immediately.
"""

import html
import os
import re
import sys
import threading
from contextvars import ContextVar
from datetime import date as datetime_date
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired, TypedDict
from zoneinfo import ZoneInfo

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from pydantic import Field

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
TZ = ZoneInfo(os.environ.get('WILO_TZ', 'America/Toronto'))  # the day when nobody says where the user is


CHAT_TZ = ContextVar('chat_tz', default=None)  # the user's own, from the phone or browser, while /chat runs


def zone(name):
    """The time zone called `name`, or TZ when it's missing or not one we know."""
    try:
        return ZoneInfo(name) if name and isinstance(name, str) and len(name) <= 64 else TZ
    except (KeyError, ValueError, OSError):  # ZoneInfoNotFoundError is a KeyError
        return TZ


def _today():
    return datetime.now(CHAT_TZ.get() or TZ).date().isoformat()


def db():
    """Firestore: days, events, todos, sign-in (OAuth docs; it also sets up the Firebase app the ID token checks
    need)."""
    global _db
    _db = _db or wilo_data.connect()
    return _db


def store():
    """Postgres (WILO_DATABASE_URL, #241): workouts, the coaching profile, the chat's own records and exercise demos.
    A connection per thread (a transaction on a shared one would take in another thread's statements), made again
    if it drops."""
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


# ---- workout shapes: the columns the coach's tools write (migrations/001_training.sql) ---------------------------
# The MCP schemas of assign_workout and change_workout come from these. Postgres' constraints check the rest.

Number = Annotated[float, Field(ge=0)]


class PlannedSet(TypedDict):
    """One planned set (training.sets planned_*). Leave a value out for none."""
    lbs: NotRequired[Number | None]
    reps: NotRequired[Number | None]
    seconds: NotRequired[Annotated[Number | None, Field(description='Time in seconds, for a timed exercise.')]]
    tags: NotRequired[Annotated[dict[str, str], Field(
        description="A value per custom column (the exercise's tag_keys), e.g. {\"Side\": \"L\"}.")]]


class Exercise(TypedDict):
    """One exercise of the plan (training.workout_exercises) with its planned sets, in order."""
    name: Annotated[str, Field(min_length=1, description='Free text, as the user calls it.')]
    cue: NotRequired[Annotated[str | None, Field(description='Advice shown with the exercise in the tracker.')]]
    timed: NotRequired[Annotated[bool, Field(description='true: the sets are times (seconds), not reps.')]]
    rest_seconds: NotRequired[Annotated[int | None, Field(ge=0, description='Rest between sets, in seconds.')]]
    tag_keys: NotRequired[Annotated[list[str], Field(
        max_length=1, description='A custom column the tracker shows for each set, e.g. ["Side"].')]]
    sets: list[PlannedSet]


class AddOp(TypedDict):
    """Add an exercise to the plan, at position (0 = first) or last."""
    op: Literal['add']
    exercise: Exercise
    position: NotRequired[Annotated[int, Field(ge=0)]]


class RemoveOp(TypedDict):
    """Take an exercise out of the plan (its row stays, status removed)."""
    op: Literal['remove']
    exercise_id: int


class MoveOp(TypedDict):
    """Move an exercise to position (0 = first)."""
    op: Literal['move']
    exercise_id: int
    position: Annotated[int, Field(ge=0)]


class SetOp(TypedDict):
    """Change an exercise's columns; the ones left out stay. sets replaces its planned sets."""
    op: Literal['set']
    exercise_id: int
    name: NotRequired[Annotated[str, Field(min_length=1)]]
    cue: NotRequired[str | None]
    timed: NotRequired[bool]
    rest_seconds: NotRequired[Annotated[int | None, Field(ge=0)]]
    tag_keys: NotRequired[Annotated[list[str], Field(max_length=1)]]
    sets: NotRequired[list[PlannedSet]]


Op = Annotated[AddOp | RemoveOp | MoveOp | SetOp, Field(discriminator='op')]


def recent_workouts(status: Literal['planned', 'in progress', 'done'] | None = None, limit: int = 5) -> dict[str, Any]:
    """The user's workouts (at most 7), optionally only one status. planned: earliest day first (today's is first
    unless an earlier one was skipped); otherwise newest first. Each is the workout (id, name, date, status: planned,
    'in progress' while they train, 'done' after Finish; changes: how often the plan was changed) and its exercises
    (id, name, ...), each with its sets: planned_lbs / planned_reps / planned_seconds / planned_tags are the plan,
    lbs / reps / seconds / tags / done what the user logged. Exercises the user added in the tracker have origin
    'user'. Trimmed: null, empty or false fields are left out (a set without done wasn't done); a done workout's sets
    leave out the plan. get_workout has all of one workout."""
    return {'workouts': wilo_data.recent(store(), current_uid(), status, limit)}


def current_workout() -> dict[str, Any]:
    """The workout the user is on: the one in progress, else today's plan (else it says what's planned next). Text: the
    workout's name and id, then one line per exercise: its id, name, the plan as it is now and the sets done so far
    (reps@lbs; s = seconds; 3×10 = three sets of 10; a blank weight is left out). The ids are the ones
    change_workout takes."""
    return {'workout': wilo_data.current(store(), current_uid(), _today())}


def training_summary(days: int = 14) -> dict[str, Any]:
    """Recent training as text, at most 28 days: one line per workout, newest first, with the sets done (reps@lbs;
    s = seconds; 3×10 = three sets of 10; a blank weight is left out), the user's notes and what wasn't done; then the
    workouts planned from today on. recent_workouts and get_workout have the full detail."""
    return {'summary': wilo_data.summary(store(), current_uid(), _today(), days)}


def get_workout(workout_id: int) -> dict[str, Any]:
    """One workout by its id, as recent_workouts shows them but whole: every exercise (ones taken out too, with their
    status) and every set, planned and logged."""
    return wilo_data.get(store(), current_uid(), workout_id)


def exercise_history(name: str, limit: int = 5) -> dict[str, Any]:
    """What was logged on an exercise, newest first: one entry per time it was done, with its workout (workout_id,
    workout, date, status) and its sets (lbs, reps, seconds, tags, done). Loose match on the name (case, spacing,
    punctuation, plurals, word order), so 'push up' finds 'Pushups'. For synonyms, check exercise_names first."""
    return {'history': wilo_data.history(store(), current_uid(), name, limit)}


def exercise_names() -> dict[str, Any]:
    """Every distinct exercise name the user has logged, with how often and when last done.
    Names are free text, so the same exercise can appear under several names."""
    return {'names': wilo_data.names(store(), current_uid())}


def assign_workout(date: Annotated[datetime_date, Field(description='The day it is for, YYYY-MM-DD.')],
                   name: str, exercises: list[Exercise], write: bool = False) -> dict[str, Any]:
    """Plan a new workout: its name, the day it's for and its exercises in order, each with its planned sets. Returns
    the workout's id and its exercises' ids, names and number of sets, not the whole workout. Dry run unless
    write=True (a dry run has no ids yet)."""
    return wilo_data.assign(store(), current_uid(), date, name, exercises, write, datetime.now(timezone.utc))


def change_workout(workout_id: int, ops: list[Op] = [], name: str | None = None,
                   date: Annotated[datetime_date | None, Field(description='Move it to this day, YYYY-MM-DD.')] = None,
                   write: bool = False) -> dict[str, Any]:
    """Change a planned or in-progress workout: rename it, move it to another day, and change its plan with ops,
    applied in order, naming exercises by their ids: add, remove, move, set. Only the plan's exercises can be
    changed, not ones the user added in the tracker. What the user logged is never touched; the tracker shows the
    change right away. Returns the plan's exercises (id, name, number of planned sets) after the change. Dry run
    unless write=True (a dry run has no ids for new exercises yet)."""
    return wilo_data.change(store(), current_uid(), workout_id, ops, write, datetime.now(timezone.utc), name=name,
                            day=date)


def reopen_workout(workout_id: int, write: bool = False) -> dict[str, Any]:
    """Reopen a finished workout: back to in progress, the same as tapping Done ✓ in the tracker. Its logged
    sets stay, and change_workout works on it again; the tracker shows it right away. Dry run unless write=True."""
    return wilo_data.reopen(store(), current_uid(), workout_id, write, datetime.now(timezone.utc))


def delete_workout(workout_id: int, write: bool = False) -> dict[str, Any]:
    """Delete a workout that holds no training: not done and no set logged. Workouts with logged sets are
    refused. Returns the deleted workout. Dry run unless write=True."""
    return wilo_data.delete_workout(store(), current_uid(), workout_id, write)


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


TOOLS = [coaching_method, get_profile, update_profile, current_workout, training_summary, recent_workouts, get_workout, exercise_history, exercise_names,
         assign_workout, change_workout, reopen_workout, delete_workout, list_todos, add_todo, update_todo, delete_todo, get_day, recent_days, update_day,
         list_events, add_event, update_event, delete_event]


def make_server(provider=None, issuer=None):
    """The WILO MCP server, plus the tracker's /chat, /media and /tracker (its workouts on Postgres). With a provider: OAuth sign-in (SDK endpoints) plus our Firebase login page."""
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
    from wilo.plans import add_plan_routes
    add_plan_routes(s)
    from wilo.tracker_api import add_tracker_routes
    add_tracker_routes(s)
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
