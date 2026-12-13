"""
Coach chat inside the tracker: POST /chat on the connector server (phase 1 of the "Willow is the home" pivot).

The tracker sends {message, chatId?} with the user's Firebase ID token. The server runs Claude over the same
tools the connector serves (it reads them from the MCP server, so there is one list), with a context we build,
and returns the reply. Claude never picks whose data it touches: the uid comes from the verified token and is
handed to the tools through mcp_server.CHAT_UID.

    POST /chat   Authorization: Bearer <Firebase ID token>
                 {"message": "...", "chatId": "<from an earlier reply, or omitted for a new chat>",
                  "screen": <optional: the workout on the tracker's screen, see screen_line>}
              →  {"chatId": "...", "reply": "...", "tools": ["recent_workouts", ...],
                  "choices": ["Yes", "No"] (only when the coach called offer_choices: the tracker shows buttons, #246),
                  "chip": {tool, args, say, rule} (only when the turn ended on a passing dry run: a tap saves it, #254)}
    POST /chat/apply  {"chatId", "chip", "message"?, "screen"?, "turnId"?} → {"chatId", "reply", "ok", "tools"}: runs
                 the chip's tool with write=True, no Claude call (wilo/chips.py). Stored as a turn with route='rules'.

The router (#255, WILO_ROUTER=off|rules|jev, default off): with a workout on screen, a message that asks for one
clear change is answered by wilo/router.py, no Claude call: {"chatId", "reply": "Drop Seated rows?", "chip",
"ask": true, "turnId"}. The tracker shows Yes (POST /chat/apply) and Ask Wilo (the message again with "ask": true,
which skips the router). jev needs TYPESAFE_API_KEY.

Who may use it: WILO_CHAT_UIDS (comma-separated), default the uid in config/wilo.json. It spends our API key,
so it is not open to every Google account that can sign in. Each user also has a daily cap (WILO_CHAT_DAILY_LIMIT).

Storage (server only; browsers are denied everything outside users/{uid} by firestore.rules):
    chat_threads/{chatId}               uid, createdAt, context (frozen when the chat starts)
    chat_threads/{chatId}/turns/{0001}  messages: the turn's API messages as a JSON string (Firestore can't
                                        hold nested arrays). Append-only, so earlier turns, thinking blocks
                                        included, go back to the API byte for byte.
    chat_threads/{chatId}/usage/{at}    uid, at, calls: one per model call (model, stop, usage as the API reports
                                        it, tools called). Every request, refusals included (#143: the real
                                        token counts; scripts/token-cost/usage_report.py adds them up).
    chat_usage/{uid}_{date}             count: requests today
    chat_spend/{uid}                    usd: what this user's chat has cost in total (for the spend cap)
    chat_feedback/{chatId}              uid, chatId, rating (bad|good|great), note?, at: "How's Wilo doing?"
With WILO_DATABASE_URL set (#241) they are Postgres rows instead (migrations/003_traces.sql, 006), and nothing here
touches Firestore but the sign-in check:
    traces.threads                      id (the chatId), uid, created_at, context (frozen when the chat starts)
    traces.turns                        one per request, added before Claude runs: user_text, then messages (the
                                        turn's API messages, replayed as they are), latency, error. A refusal or an
                                        API error stores no messages.
    traces.llm_calls, traces.tool_calls one per model call (tokens, cost_usd) and per tool call (wilo/traces.py)
    spend = sum(llm_calls.cost_usd) per uid; today's requests = the user's turns since local midnight
    traces.feedback                     one rating per chat
Wilo's workout edits in a chat carry its thread and turn id (training.CHAT_TURN -> training.edits).

Env: ANTHROPIC_API_KEY (Render dashboard), WILO_CHAT_MODEL (default claude-sonnet-5-5), WILO_CHAT_EFFORT
(default medium), WILO_CHAT_UIDS, WILO_CHAT_DAILY_LIMIT (default 100), WILO_CHAT_SPEND_LIMIT (dollars per user,
default 5), WILO_CHAT_UNCAPPED (no spend cap; default the config uid), WILO_TZ (default America/Toronto).
"""

import json
import os
import re
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import anthropic

from wilo import choices as offer_mod
from wilo import data as wilo_data
from wilo import chips, router, router_read, token_cost, traces, training

_pg = wilo_data._pg  # True for a Postgres connection (srv.store() with WILO_DATABASE_URL set)

# The chat's cache lasts an hour, not the default 5 minutes (#143). A message after a rest longer than 5 minutes
# rewrote the whole chat at 1.25x input price: 54% of the bill. A 1-hour write costs 2x, once; reads are 0.1x.
CHAT_CACHE = {'type': 'ephemeral', 'ttl': '1h'}
MODEL = os.environ.get('WILO_CHAT_MODEL', 'claude-sonnet-5-5')
EFFORT = os.environ.get('WILO_CHAT_EFFORT', 'medium')
DAILY_LIMIT = int(os.environ.get('WILO_CHAT_DAILY_LIMIT', 100))
# Total a user's chat may cost us, in dollars, before the coach stops answering. A setting, not code: change it on
# Render. The owner (WILO_CHAT_UNCAPPED, default the uid in config/wilo.json) has no cap.
SPEND_LIMIT = float(os.environ.get('WILO_CHAT_SPEND_LIMIT', 5))
# What a signed-in account that isn't on WILO_CHAT_UIDS sees, right after sign-in and if it tries to chat.
WAITLIST_REPLY = ("Thanks for signing up! If you're on the invite list, your account will be activated shortly. "
                  "If you aren't, stay tuned: we'll email you once Wilo goes into public beta.")
SPEND_LIMIT_REPLY = ("You've used up the free coaching for now. Your workouts are all saved. "
                     "Thom will get in touch about keeping Wilo going.")
TZ = ZoneInfo(os.environ.get('WILO_TZ', 'America/Toronto'))
MAX_STEPS = 12  # model calls per message: enough for a read-heavy plan, a stop for a runaway loop
MAX_MESSAGE = 4000
RATINGS = ('bad', 'good', 'great')  # "How's Wilo doing?" in the chat (POST /chat/feedback)
# After an hour with no message the chat's cache has expired, so carrying the chat on would rewrite all of it at 2x
# (#143: a chat kept all day cost more after each gap than the rest of it). Start a fresh one instead; the coach
# reads the user's data through the tools anyway.
IDLE = timedelta(hours=1)
BETAS = ['server-side-fallback-2026-07-01']  # with fallbacks='default': a declined request reruns on another model

# The tracker's own hosts (live and PR previews) and local testing.
ORIGIN = re.compile(r'https://wilo2-1ee44(--[a-z0-9-]+)?\.(web\.app|firebaseapp\.com)|https://(www\.)?hiwilo\.com'
                    r'|http://(localhost|127\.0\.0\.1)(:\d+)?')

# Where this chat runs (client-specific). How to coach lives only in coach.md, appended below.
ROLE = """You are Wilo, chatting with the user inside the WILO Tracker on their phone, often at the gym.
Follow the coaching method below."""

_client = None
_tools = None

# Chat-only tool (#246): not on the connector, since it drives this chat's UI. Its description says what it does,
# never when to use it: that is coach.md's business. Calling it ends the turn (see turn()). Its options can carry
# their action, run on tap without a model call (#255): wilo/choices.py.
CHOICES, CHOICES_TOOL, CHOICES_SHOWN = offer_mod.CHOICES, offer_mod.TOOL, offer_mod.SHOWN
MAX_CHOICES, MAX_CHOICE = offer_mod.MAX_CHOICES, offer_mod.MAX_CHOICE


def client():
    global _client
    _client = _client or anthropic.AsyncAnthropic()
    return _client


def allowed_uids():
    return {u.strip() for u in os.environ.get('WILO_CHAT_UIDS', wilo_data.CONFIG['uid']).split(',') if u.strip()}


def uncapped_uids():
    return {u.strip() for u in os.environ.get('WILO_CHAT_UNCAPPED', wilo_data.CONFIG['uid']).split(',') if u.strip()}


def verified_uid(request):
    """The uid in the request's Firebase ID token (Authorization: Bearer ...), or None. Also used by the tracker's
    API (wilo/tracker_api.py)."""
    from firebase_admin import auth as firebase_auth
    srv.db()  # initialises the Firebase app the token check needs (no reads)
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ').strip()
        return firebase_auth.verify_id_token(token)['uid']
    except Exception:
        return None


def spent(db, uid):
    """Dollars this user's chat has cost so far. Firestore: counted since the cap shipped. Postgres: every call."""
    if _pg(db):
        return float(db.execute('SELECT coalesce(sum(cost_usd), 0) FROM traces.llm_calls WHERE uid = %s',
                                [uid]).fetchone()[0])
    snap = db.collection('chat_spend').document(uid).get()
    return ((snap.to_dict() or {}).get('usd', 0) if snap.exists else 0)


def add_spend(db, uid, calls, now):
    """Add this request's cost atomically (Increment on the server), so two messages finishing together can't
    overwrite each other's spend. The check before a message is a plain read: concurrent messages can overshoot the
    cap by at most one message each, since the cost is only known after Claude answers."""
    from google.cloud.firestore import Increment
    cost = sum(token_cost.call_cost(c) for c in calls)
    db.collection('chat_spend').document(uid).set({'uid': uid, 'usd': Increment(cost), 'updated': now.isoformat()},
                                                  merge=True)


async def tools():
    """The connector's tools as API tool definitions, in the MCP server's order (stable, so the cache holds)."""
    global _tools
    if _tools is None:
        listed = await srv.server.list_tools()
        _tools = [{'name': t.name, 'description': (t.description or '') + (chips.NOTE if t.name in chips.WRITE_TOOLS else ''),
                   'input_schema': getattr(t, 'input_schema', None) or getattr(t, 'inputSchema', None)} for t in listed]
        _tools.append(CHOICES_TOOL)  # last, so the connector tools' order (and the cache) stays the same
    return _tools


def clean_choices(args):
    """offer_choices' input → the button labels, or None if they aren't 2-6 short, distinct labels (wilo/choices.py)."""
    return offer_mod.clean(args)


def pending_results(history):
    """Tool results the last stored turn still owes: offer_choices ends a turn before its result is sent, so the
    user's next message carries it. [] when the last message isn't an assistant's tool call."""
    last = history[-1] if history else None
    if not last or last['role'] != 'assistant' or not isinstance(last['content'], list):
        return []
    return [{'type': 'tool_result', 'tool_use_id': b['id'], 'content': CHOICES_SHOWN}
            for b in last['content'] if b.get('type') == 'tool_use']


async def run_tool(name, args):
    """One tool call → a tool_result's content and whether it failed. Errors go back to Claude, not the user."""
    try:
        res = await srv.server.call_tool(name, args)
    except Exception as err:  # unknown tool, bad arguments
        return str(err), True
    structured = getattr(res, 'structured_content', None)
    text = json.dumps(structured) if structured is not None else ''.join(getattr(c, 'text', '') for c in res.content)
    return text, bool(res.is_error)


def context(uid, now):
    """What the coach knows when a chat starts. Frozen with the chat: changing it later would edit the prompt
    under earlier turns. The coach reads anything fresher through the tools."""
    local = now.astimezone(TZ)
    profile = wilo_data.profile(srv.store(), uid)
    return (f"Today is {local:%A %Y-%m-%d}, {local:%H:%M} in {TZ.key}.\n\n"
            f"The user's coaching profile (get_profile):\n{json.dumps(profile, default=str)}")


def system(ctx):
    """Tools + this first block are the same for every chat, so they're cached for an hour: rests between sets
    outlast the default 5 minutes. The chat itself (from ctx on) is cached for an hour too, in turn() (#143)."""
    method = (srv.HERE / 'coach.md').read_text()
    return [{'type': 'text', 'text': f'{ROLE}\n\n# Coaching method\n\n{method}',
             'cache_control': {'type': 'ephemeral', 'ttl': '1h'}},
            {'type': 'text', 'text': ctx}]


def use_quota(db, uid, now):
    """Count this request against today's cap. False once the cap is reached. On Postgres the count is today's
    turns, and the request's own turn row (start_turn) is what counts it."""
    if _pg(db):
        midnight = now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        return db.execute('SELECT count(*) FROM traces.turns WHERE uid = %s AND at >= %s',
                          [uid, midnight]).fetchone()[0] < DAILY_LIMIT
    ref = db.collection('chat_usage').document(f'{uid}_{now.astimezone(TZ):%Y-%m-%d}')
    snap = ref.get()
    count = (snap.to_dict() or {}).get('count', 0) if snap.exists else 0
    if count >= DAILY_LIMIT:
        return False
    ref.set({'uid': uid, 'count': count + 1})
    return True


def load_thread(db, uid, chat_id, now):
    """(chat_id, ref, context, history), a new thread when chat_id is None or the chat has been idle for over IDLE.
    None if it isn't this user's. On Postgres ref is the chat id."""
    if _pg(db):
        return _pg_load_thread(db, uid, chat_id, now)
    if chat_id is None:
        chat_id = secrets.token_urlsafe(12)
        ref = db.collection('chat_threads').document(chat_id)
        ctx = context(uid, now)
        ref.set({'uid': uid, 'createdAt': now.isoformat(), 'context': ctx})
        return chat_id, ref, ctx, []
    ref = db.collection('chat_threads').document(chat_id)
    snap = ref.get()
    if not snap.exists or snap.to_dict().get('uid') != uid:
        return None
    turns = sorted(ref.collection('turns').stream(), key=lambda s: s.id)
    last = (turns[-1].to_dict().get('at') if turns else None) or snap.to_dict().get('createdAt')
    if last and now - datetime.fromisoformat(last) > IDLE:
        return load_thread(db, uid, None, now)
    return chat_id, ref, snap.to_dict()['context'], [m for t in turns for m in json.loads(t.to_dict()['messages'])]


def _pg_load_thread(conn, uid, chat_id, now):
    if chat_id is None:
        chat_id, ctx = secrets.token_urlsafe(12), context(uid, now)
        conn.execute('INSERT INTO traces.threads (id, uid, created_at, context) VALUES (%s, %s, %s, %s)',
                     [chat_id, uid, now, ctx])
        return chat_id, chat_id, ctx, []
    row = conn.execute('SELECT created_at, context, (SELECT max(at) FROM traces.turns WHERE thread_id = t.id AND '
                       'uid = t.uid) FROM traces.threads t WHERE id = %s AND uid = %s', [chat_id, uid]).fetchone()
    if row is None:
        return None
    created, ctx, last = row
    if now - (last or created) > IDLE or ctx is None:  # no context: expired (traces.expire_content)
        return _pg_load_thread(conn, uid, None, now)
    turns = conn.execute('SELECT messages FROM traces.turns WHERE thread_id = %s AND uid = %s AND messages IS NOT NULL '
                         'ORDER BY at, id', [chat_id, uid]).fetchall()
    return chat_id, chat_id, ctx, [m for (msgs,) in turns for m in msgs]


def start_turn(db, uid, chat_id, now, message):
    """Postgres: this request's traces.turns row, before Claude runs (it counts against today's cap even if Claude
    fails). Its id links Wilo's edits to it. None on Firestore."""
    if not _pg(db):
        return None
    return db.execute('INSERT INTO traces.turns (uid, thread_id, at, user_text) VALUES (%s, %s, %s, %s) RETURNING id',
                      [uid, chat_id, now, traces.user_text([{'role': 'user', 'content': message}])]).fetchone()[0]


def save_turn(db, uid, ref, turn_id, now, history, new, calls, capped, latency_ms=None, error=None):
    """Store one request: its messages (none for a refusal), its model calls and what they cost."""
    if not _pg(db):
        ref.collection('usage').document(now.isoformat()).set({'uid': uid, 'at': now.isoformat(), 'calls': calls})
        if capped:
            add_spend(db, uid, calls, now)
        if new:
            n = len(list(ref.collection('turns').stream())) + 1
            ref.collection('turns').document(f'{n:04d}').set({'messages': json.dumps(new), 'at': now.isoformat()})
        return
    from psycopg.types.json import Jsonb
    turn, rows = traces.turn_rows(new or None, {'calls': calls}, traces.tool_results(history + new), Counter())
    rows = rows if calls else []  # a tapped choice that ran its action (wilo/choices.py) made no model call
    with db.transaction():
        db.execute('UPDATE traces.turns SET messages = %s, latency_ms = %s, error = %s WHERE id = %s AND uid = %s',
                   [Jsonb(new) if new else None, latency_ms, error or turn['error'], turn_id, uid])
        traces.insert_calls(db, turn_id, uid, now, rows, MODEL)


def screen_line(screen):
    """What the tracker has on screen (fe/index.html window.__screen) as one line before the user's message, so the
    coach knows which workout they mean and where they are in it (replaces #124). Per message, not frozen with the
    chat: one chat a day can span workouts. Facts only; how to use them is coach.md's business. '' when there's no
    workout on screen or it doesn't parse: a bad screen never blocks a message."""
    if not isinstance(screen, dict) or not screen.get('docId'):
        return ''
    clean = lambda v, n=80: ' '.join(str(v).split())[:n]
    try:
        parts = [f'workout "{clean(screen.get("name") or "")}" (docId {clean(screen["docId"], 128)})']
        at = screen.get('at')
        if screen.get('finished'):
            parts.append('finished')
        elif isinstance(at, dict):
            parts.append(f"next up: exercise {int(at['index'])} of {int(screen['exercises'])}, {clean(at['name'])}, "
                         f"set {int(at['set'])} of {int(at['sets'])}")
        parts.append(f"{int(screen['done'])} of {int(screen['sets'])} sets done")
    except (KeyError, TypeError, ValueError):
        return ''
    return '[Tracker app, not typed by the user: ' + '; '.join(parts) + ']'


def router_mode():
    """WILO_ROUTER: off (default), rules (wilo/router.py's patterns only, free) or jev (+ the Jev classifier)."""
    mode = os.environ.get('WILO_ROUTER', 'off').strip().lower()
    return mode if mode in ('rules', 'jev') else 'off'


_jev = None


def classifier(mode):
    global _jev
    if mode != 'jev' or not os.environ.get('TYPESAFE_API_KEY'):
        return None
    _jev = _jev or router.jev_classifier(os.environ['TYPESAFE_API_KEY'])
    return _jev


def route_message(db, uid, screen, message, now, mode):
    """The router's chip for this message, or None (then Claude answers). Needs the workout on screen; the chip
    is a dry run that passed, so a tap can't fail on a stale name. Never raises: the router must not block a
    message. Runs in a worker thread (Jev is a blocking HTTP call)."""
    try:
        today = now.astimezone(TZ).date()
        doc_id = screen.get('docId') if isinstance(screen, dict) else None
        doc = wilo_data._read(db, uid, doc_id) if isinstance(doc_id, str) and doc_id else None
        if doc and doc.get('status') != 'done' and doc.get('exercises'):
            workout = {'docId': doc_id, 'name': doc.get('name') or '', 'assignedFor': doc.get('assignedFor'),
                       'exercises': [{'exId': e.get('exId'), 'name': e.get('name') or '', 'sets': e.get('sets') or []}
                                     for e in doc['exercises']]}
        else:
            workout = {'docId': None, 'name': '', 'exercises': []}   # no workout on screen: only a lookup can match
        prop = router.route(message, workout, today, classifier(mode))
        if not prop:
            return None, None, None
        meta = {k: v for k, v in (prop.get('meta') or {}).items() if k != '_raw'}
        if prop.get('read'):   # a lookup: answered from the data, no Claude; nothing to show → Claude
            answer = router_read.reply(prop['read'], db, uid, today)
            return None, {**meta, 'read': prop['read'], 'rule': prop.get('rule')}, answer
        chip = chips.from_proposal(prop, doc_id)
        if chip is None or not wilo_data.change(db, uid, doc_id, chip['args']['ops'], False, now).get('ok'):
            return None, None, None
        return chip, meta, None
    except Exception as err:
        print(f'chat: router failed {err!r}', flush=True)
        return None, None, None


def start_rules_turn(db, uid, chat_id, now, said, rule, meta):
    """Postgres: a turn answered without Claude (route='rules'). None on Firestore."""
    if not _pg(db):
        return None
    from psycopg.types.json import Jsonb
    return db.execute('INSERT INTO traces.turns (uid, thread_id, at, user_text, route, route_rule, route_meta) '
                      "VALUES (%s, %s, %s, %s, 'rules', %s, %s) RETURNING id",
                      [uid, chat_id, now, said, rule, Jsonb(meta) if meta else None]).fetchone()[0]


def rules_turn(db, uid, chat_id, turn_id):
    """The router's turn a tap completes: this user's, in this chat, answered by rules, not yet completed."""
    if not _pg(db) or not isinstance(turn_id, int):
        return None
    row = db.execute("SELECT id FROM traces.turns WHERE id = %s AND uid = %s AND thread_id = %s AND route = 'rules' "
                     'AND messages IS NULL AND error IS NULL', [turn_id, uid, chat_id]).fetchone()
    return row[0] if row else None


def save_tap(db, uid, ref, turn_id, now, new, latency_ms, error=None):
    """Store a tap: its messages (none when it failed) in the chat. No model calls, so no llm_calls rows."""
    if not _pg(db):
        if new:
            n = len(list(ref.collection('turns').stream())) + 1
            ref.collection('turns').document(f'{n:04d}').set({'messages': json.dumps(new), 'at': now.isoformat(),
                                                              'route': 'rules'})
        return
    from psycopg.types.json import Jsonb
    db.execute('UPDATE traces.turns SET messages = %s, latency_ms = %s, error = %s WHERE id = %s AND uid = %s',
               [Jsonb(new) if new else None, latency_ms, error, turn_id, uid])


def reply_text(content):
    return '\n\n'.join(b['text'] for b in content if b.get('type') == 'text' and b.get('text')).strip()


async def turn(ctx, history, message):
    """Run one user message through Claude and the tools. Returns (new messages to store, reply, tools used, calls:
    each model call's usage, choices: offer_choices' buttons or None). A refusal stores no messages, so the
    declined exchange never goes back to the API.

    offer_choices alone in a response ends the turn there, without a second model call: its tool result is owed and
    goes in front of the user's next message (pending_results), so stored turns stay valid and unchanged."""
    owed = pending_results(history)
    new = [{'role': 'user', 'content': owed + [{'type': 'text', 'text': message}] if owed else message}]
    used, replies, calls, choices = [], [], [], None
    for _ in range(MAX_STEPS):
        resp = await client().beta.messages.create(
            model=MODEL, max_tokens=16000, betas=BETAS, fallbacks='default',
            output_config={'effort': EFFORT}, cache_control=CHAT_CACHE,
            system=system(ctx), tools=await tools(), messages=history + new)
        u = resp.usage  # input = read + write + in (in: tokens after the last cache breakpoint)
        print(f'chat: {resp.model} stop={resp.stop_reason} in={u.input_tokens} read={u.cache_read_input_tokens or 0} '
              f'write={u.cache_creation_input_tokens or 0} out={u.output_tokens}', flush=True)
        calls.append({'model': resp.model, 'stop': resp.stop_reason, 'usage': u.model_dump(mode='json', exclude_none=True),
                      'tools': [b.name for b in resp.content if b.type == 'tool_use']})
        if resp.stop_reason == 'refusal':
            return [], "Sorry, I can't help with that one.", used, calls, None
        content = [b.model_dump(mode='json', exclude_none=True) for b in resp.content]
        new.append({'role': 'assistant', 'content': content})
        replies.append(reply_text(content))
        if resp.stop_reason != 'tool_use':
            break
        uses = [b for b in content if b['type'] == 'tool_use']
        offered = [clean_choices(b['input']) for b in uses if b['name'] == CHOICES]
        if uses and len(offered) == len(uses) and all(offered):
            used.append(CHOICES)
            choices = offered[-1]
            question = uses[-1]['input'].get('question')
            if not replies[-1] and isinstance(question, str):
                replies[-1] = question.strip()
            break
        results = []
        for block in uses:
            used.append(block['name'])
            if block['name'] == CHOICES:
                opts = clean_choices(block['input'])
                choices = opts or choices
                text, failed = (CHOICES_SHOWN, False) if opts else (
                    f'options must be 2-{MAX_CHOICES} distinct labels, each up to {MAX_CHOICE} characters', True)
            else:
                text, failed = await run_tool(block['name'], block['input'])
            results.append({'type': 'tool_result', 'tool_use_id': block['id'], 'content': text, 'is_error': failed})
        new.append({'role': 'user', 'content': results})
    else:
        replies.append('(I stopped there: that took more steps than I allow myself. Ask me to carry on.)')
    return new, '\n\n'.join(r for r in replies if r), used, calls, choices


def cors(request):
    """CORS headers for the tracker's own hosts (also used by wilo/media.py)."""
    origin = request.headers.get('origin', '')
    if not ORIGIN.fullmatch(origin):
        return {}
    return {'Access-Control-Allow-Origin': origin, 'Vary': 'Origin',
            'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
            'Access-Control-Allow-Headers': 'Authorization, Content-Type', 'Access-Control-Max-Age': '600'}


def add_chat_routes(s):
    from starlette.responses import JSONResponse, Response

    @s.custom_route('/chat/feedback', methods=['POST', 'OPTIONS'])
    async def feedback(request):
        """The user rates a chat: {"chatId", "rating": bad|good|great, "note"?: what to do better or what made it great}. One doc
        per chat in chat_feedback/{chatId} (traces.feedback on Postgres); rating again or adding the note updates it."""
        headers = cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        uid = verified_uid(request)
        if uid is None:
            return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
        try:
            body = await request.json()
            chat_id, rating, note = body['chatId'], body['rating'], body.get('note')
            assert isinstance(chat_id, str) and rating in RATINGS
            assert note is None or (isinstance(note, str) and len(note) <= MAX_MESSAGE)
        except Exception:
            return JSONResponse({'error': f'send {{"chatId", "rating": {"|".join(RATINGS)}, "note"?}}'},
                                status_code=400, headers=headers)
        db, at, note = srv.store(), datetime.now(timezone.utc), (note or '').strip() or None
        if _pg(db):
            if not db.execute('SELECT 1 FROM traces.threads WHERE id = %s AND uid = %s', [chat_id, uid]).fetchone():
                return JSONResponse({'error': 'chat not found'}, status_code=404, headers=headers)
            db.execute('INSERT INTO traces.feedback (thread_id, uid, at, rating, note) VALUES (%s, %s, %s, %s, %s) '
                       'ON CONFLICT (thread_id) DO UPDATE SET at = EXCLUDED.at, rating = EXCLUDED.rating, '
                       'note = coalesce(EXCLUDED.note, traces.feedback.note)', [chat_id, uid, at, rating, note])
            return JSONResponse({'ok': True}, headers=headers)
        snap = db.collection('chat_threads').document(chat_id).get()
        if not snap.exists or snap.to_dict().get('uid') != uid:
            return JSONResponse({'error': 'chat not found'}, status_code=404, headers=headers)
        doc = {'uid': uid, 'chatId': chat_id, 'rating': rating, 'at': at.isoformat()}
        if note:
            doc['note'] = note
        db.collection('chat_feedback').document(chat_id).set(doc, merge=True)
        return JSONResponse({'ok': True}, headers=headers)

    @s.custom_route('/chat/access', methods=['GET', 'OPTIONS'])
    async def access(request):
        """Is the coach chat open for this account? The tracker asks right after sign-in, so a new account hears
        it's on the waitlist before it types anything. {"open": bool, "message": the words to show when closed}."""
        headers = cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        uid = verified_uid(request)
        if uid is None:
            return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
        if uid in allowed_uids():
            return JSONResponse({'open': True}, headers=headers)
        return JSONResponse({'open': False, 'message': WAITLIST_REPLY}, headers=headers)

    @s.custom_route('/chat', methods=['POST', 'OPTIONS'])
    async def chat(request):
        headers = cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)

        def fail(status, error):
            return JSONResponse({'error': error}, status_code=status, headers=headers)

        uid = verified_uid(request)
        if uid is None:
            return fail(401, 'sign in again')
        if uid not in allowed_uids():
            return fail(403, WAITLIST_REPLY)
        try:
            body = await request.json()
            message, chat_id = body['message'], body.get('chatId')
            assert isinstance(message, str) and 0 < len(message.strip()) <= MAX_MESSAGE
            assert chat_id is None or isinstance(chat_id, str)
        except Exception:
            return fail(400, f'send {{"message": "...", "chatId": optional}}, message up to {MAX_MESSAGE} characters')
        db, now = srv.store(), datetime.now(timezone.utc)
        capped = uid not in uncapped_uids()
        if capped and spent(db, uid) >= SPEND_LIMIT:
            return fail(402, SPEND_LIMIT_REPLY)
        if not use_quota(db, uid, now):
            return fail(429, f"that's {DAILY_LIMIT} messages today; the coach is back tomorrow")
        thread = load_thread(db, uid, chat_id, now)
        if thread is None:
            return fail(404, 'chat not found; start a new one')
        chat_id, ref, ctx, history = thread
        line = screen_line(body.get('screen'))
        text = f'{line}\n{message.strip()}' if line else message.strip()
        mode = router_mode()
        if body.get('ask') is True and _pg(db) and rules_turn(db, uid, chat_id, body.get('turnId')):
            # "Ask Wilo" instead of the router's chip: kept on the router's turn, to count its misses
            db.execute("""UPDATE traces.turns SET route_meta = coalesce(route_meta, '{}') || '{"asked": true}' """
                       'WHERE id = %s AND uid = %s', [body['turnId'], uid])
        if mode != 'off' and body.get('ask') is not True:
            import anyio
            chip, meta, answer = await anyio.to_thread.run_sync(
                lambda: route_message(srv.store(), uid, body.get('screen'), message.strip(), now, mode))
            if answer:   # a lookup answered from the data: stored like a tap, so Claude's next turn sees it
                turn_id = start_rules_turn(db, uid, chat_id, now, message.strip(), meta.get('rule') or 'lookup', meta)
                owed = pending_results(history)
                new = [{'role': 'user', 'content': owed + [{'type': 'text', 'text': text}] if owed else text},
                       {'role': 'assistant', 'content': [{'type': 'text', 'text': answer}]}]
                save_tap(db, uid, ref, turn_id, now, new, 0)
                return JSONResponse({'chatId': chat_id, 'reply': answer, 'tools': []}, headers=headers)
            if chip:
                turn_id = start_rules_turn(db, uid, chat_id, now, message.strip(), chip['rule'],
                                           {'say': chip['say'], 'ops': chip['args']['ops'], **(meta or {})})
                return JSONResponse({'chatId': chat_id, 'reply': chip['say'], 'tools': [], 'chip': chip, 'ask': True,
                                     **({'turnId': turn_id} if turn_id else {})}, headers=headers)
        turn_id, started = start_turn(db, uid, chat_id, now, text), time.monotonic()
        reset, linked = srv.CHAT_UID.set(uid), training.CHAT_TURN.set((chat_id, turn_id))
        try:
            tap = await offer_mod.tap_turn(history, message.strip(), text)  # a tapped choice that carries its action
            if tap and _pg(db):
                offer_mod.mark_route(db, uid, turn_id)
            new, reply, used, calls, choices = tap or await turn(ctx, history, text)
        except anthropic.APIError as err:
            print(f'chat: API error {err!r}', flush=True)
            if turn_id is not None:
                save_turn(db, uid, ref, turn_id, now, history, [], [], capped, error='api error')
            return fail(502, 'the coach is unavailable right now; try again in a minute')
        finally:
            srv.CHAT_UID.reset(reset)
            training.CHAT_TURN.reset(linked)
        save_turn(db, uid, ref, turn_id, now, history, new, calls, capped, int((time.monotonic() - started) * 1000))
        out = {'chatId': chat_id, 'reply': reply, 'tools': used}
        if choices:
            out['choices'] = choices
        chip = chips.offer(new)
        if chip:
            out['chip'] = chip
        return JSONResponse(out, headers=headers)

    @s.custom_route('/chat/apply', methods=['POST', 'OPTIONS'])
    async def apply(request):
        """A tap on a chip (#254): run its tool with write=True as this user, no Claude call. {"chatId", "chip":
        {tool, args, say, rule}, "message"?: the user's line (the typed message the router answered, or the button's
        label), "screen"?, "turnId"?: the router's turn this tap completes}. Shorthand: {"docId", "ops", "say"?}."""
        headers = cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)

        def fail(status, error):
            return JSONResponse({'error': error}, status_code=status, headers=headers)

        uid = verified_uid(request)
        if uid is None:
            return fail(401, 'sign in again')
        if uid not in allowed_uids():
            return fail(403, WAITLIST_REPLY)
        try:
            body = await request.json()
            chip = body.get('chip') or {'tool': 'change_workout', 'say': body.get('say') or 'Yes, save it',
                                        'args': {'doc_id': body.get('docId'), 'ops': body.get('ops')}}
            tool, args, say, rule = chips.clean(chip)
            chat_id, message = body.get('chatId'), body.get('message')
            assert chat_id is None or isinstance(chat_id, str)
            assert message is None or (isinstance(message, str) and 0 < len(message.strip()) <= MAX_MESSAGE)
        except Exception:
            return fail(400, 'send {"chatId", "chip": {"tool", "args", "say"}, "message"?} or {"docId", "ops"}')
        db, now, started = srv.store(), datetime.now(timezone.utc), time.monotonic()
        thread = load_thread(db, uid, chat_id, now)
        if thread is None:
            return fail(404, 'chat not found; start a new one')
        chat_id, ref, _, history = thread
        said = (message or say).strip()
        line = screen_line(body.get('screen'))
        text = f'{line}\n{said}' if line else said
        turn_id = rules_turn(db, uid, chat_id, body.get('turnId')) or start_rules_turn(
            db, uid, chat_id, now, said, rule, {'say': say, 'tool': tool})
        reset, linked = srv.CHAT_UID.set(uid), training.CHAT_TURN.set((chat_id, turn_id))
        try:
            result, failed = await run_tool(tool, {**args, 'write': True})
        finally:
            srv.CHAT_UID.reset(reset)
            training.CHAT_TURN.reset(linked)
        ok = not failed and chips.saved(result)
        reply = chips.done_text(say, ok)
        new = chips.tap_messages(pending_results(history), text, tool, args, result, reply) if ok else []
        save_tap(db, uid, ref, turn_id, now, new, int((time.monotonic() - started) * 1000),
                 None if ok else 'tap failed')
        if not ok:
            print(f'chat: tap failed {result[:300]}', flush=True)
        return JSONResponse({'chatId': chat_id, 'reply': reply, 'ok': ok, 'tools': [tool]}, headers=headers)


# Last: mcp_server imports this module while it builds its server, so it must find add_chat_routes defined.
from wilo import mcp_server as srv  # noqa: E402
