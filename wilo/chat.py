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
                  "choices": ["Yes", "No"] (only when the coach called offer_choices: the tracker shows buttons, #246)}

Who may use it: WILO_CHAT_UIDS (comma-separated, or * for anyone signed in), default the uid in config/wilo.json. It spends our API key,
so it is not open to every Google account that can sign in. Each user also has a daily cap (WILO_CHAT_DAILY_LIMIT)
and a weekly coaching allowance by plan, cost-weighted (wilo/billing.py, #248): when it's used up, or the free week
is over and they haven't paid, /chat answers 402 with the words to show and, when a card would open it, the pay
screen ("pay"). Tracking is never blocked.

Storage (server only; browsers are denied everything outside users/{uid} by firestore.rules):
    chat_threads/{chatId}               uid, createdAt, context (frozen when the chat starts)
    chat_threads/{chatId}/turns/{0001}  messages: the turn's API messages as a JSON string (Firestore can't
                                        hold nested arrays). Append-only, so earlier turns, thinking blocks
                                        included, go back to the API byte for byte.
    chat_threads/{chatId}/usage/{at}    uid, at, calls: one per model call (model, stop, usage as the API reports
                                        it, tools called). Every request, refusals included (#143: the real
                                        token counts; scripts/token-cost/usage_report.py adds them up).
    chat_usage/{uid}_{date}             count: requests today
    chat_spend/{uid}_{monday}           usd: what this user's chat has cost this week (for the allowance)
    chat_feedback/{chatId}              uid, chatId, rating (bad|good|great), note?, at: "How's Wilo doing?"
With WILO_DATABASE_URL set (#241) they are Postgres rows instead (migrations/003_traces.sql, 006), and nothing here
touches Firestore but the sign-in check:
    traces.threads                      id (the chatId), uid, created_at, context (frozen when the chat starts)
    traces.turns                        one per request, added before Claude runs: user_text, then messages (the
                                        turn's API messages, replayed as they are), latency, error. A refusal or an
                                        API error stores no messages.
    traces.llm_calls, traces.tool_calls one per model call (tokens, cost_usd) and per tool call (wilo/traces.py)
    this week's spend = sum(llm_calls.cost_usd) per uid since Monday; today's requests = turns since local midnight
    traces.feedback                     one rating per chat
Wilo's workout edits in a chat carry its thread and turn id (training.CHAT_TURN -> training.edits).

Env: ANTHROPIC_API_KEY (Render dashboard), WILO_CHAT_MODEL (default claude-sonnet-5-5), WILO_CHAT_EFFORT
(default medium), WILO_CHAT_UIDS, WILO_CHAT_DAILY_LIMIT (default 100), WILO_CHAT_UNCAPPED (no allowance or plan check; default
the config uid), WILO_TZ (default America/Toronto). The allowance and plans: wilo/billing.py.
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

from wilo import data as wilo_data
from wilo import billing, token_cost, traces, training

_pg = wilo_data._pg  # True for a Postgres connection (srv.store() with WILO_DATABASE_URL set)

# The chat's cache lasts an hour, not the default 5 minutes (#143). A message after a rest longer than 5 minutes
# rewrote the whole chat at 1.25x input price: 54% of the bill. A 1-hour write costs 2x, once; reads are 0.1x.
CHAT_CACHE = {'type': 'ephemeral', 'ttl': '1h'}
MODEL = os.environ.get('WILO_CHAT_MODEL', 'claude-sonnet-5-5')
EFFORT = os.environ.get('WILO_CHAT_EFFORT', 'medium')
DAILY_LIMIT = int(os.environ.get('WILO_CHAT_DAILY_LIMIT', 100))
# What a signed-in account that isn't on WILO_CHAT_UIDS sees, right after sign-in and if it tries to chat.
WAITLIST_REPLY = ("Thanks for signing up! If you're on the invite list, your account will be activated shortly. "
                  "If you aren't, stay tuned: we'll email you once Wilo goes into public beta.")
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
# never when to use it: that is coach.md's business. Calling it ends the turn (see turn()).
CHOICES = 'offer_choices'
MAX_CHOICES, MAX_CHOICE = 6, 60
CHOICES_TOOL = {
    'name': CHOICES,
    'description': ('Shows short options as tap buttons under your message in the tracker chat. A tap sends that '
                    "option's text as the user's next message; the user can still type instead. Calling it ends "
                    'your turn: their answer comes back as their next message.'),
    'input_schema': {
        'type': 'object',
        'properties': {
            'options': {'type': 'array', 'items': {'type': 'string', 'maxLength': MAX_CHOICE},
                        'minItems': 2, 'maxItems': MAX_CHOICES,
                        'description': 'The button labels, in order, e.g. ["Yes", "No"].'},
            'question': {'type': 'string', 'description': 'Shown as your message if you wrote no text with it.'},
        },
        'required': ['options'],
    },
}
CHOICES_SHOWN = 'Shown to the user as buttons. Their answer is their next message.'


def client():
    global _client
    _client = _client or anthropic.AsyncAnthropic()
    return _client


def allowed_uids():
    return {u.strip() for u in os.environ.get('WILO_CHAT_UIDS', wilo_data.CONFIG['uid']).split(',') if u.strip()}


def may_chat(uid):
    """WILO_CHAT_UIDS=* opens the chat to anyone who signs in (no invites; the weekly allowance and the free week are
    the cost cap). Otherwise only the listed uids."""
    allowed = allowed_uids()
    return '*' in allowed or uid in allowed


def uncapped_uids():
    return {u.strip() for u in os.environ.get('WILO_CHAT_UNCAPPED', wilo_data.CONFIG['uid']).split(',') if u.strip()}


def verified_token(request):
    """The claims of the request's Firebase ID token (Authorization: Bearer ...): uid, email, ... or None."""
    from firebase_admin import auth as firebase_auth
    srv.db()  # initialises the Firebase app the token check needs (no reads)
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ').strip()
        claims = firebase_auth.verify_id_token(token)
        return claims if claims.get('uid') else None
    except Exception:
        return None


def verified_uid(request):
    """The uid in the request's Firebase ID token, or None. Also used by the tracker's API (wilo/tracker_api.py)
    and billing (wilo/billing.py)."""
    claims = verified_token(request)
    return claims['uid'] if claims else None


def add_spend(db, uid, calls, now):
    """Firestore: add this request's cost to the week's total atomically (Increment on the server), so two messages
    finishing together can't overwrite each other's spend. The check before a message is a plain read: concurrent
    messages can overshoot the allowance by at most one message each, since the cost is only known after Claude
    answers. (Postgres needs nothing: the week's spend is a sum over traces.llm_calls.)"""
    from google.cloud.firestore import Increment
    cost = sum(token_cost.call_cost(c) for c in calls)
    db.collection('chat_spend').document(billing.spend_key(uid, now)).set(
        {'uid': uid, 'usd': Increment(cost), 'week': f'{billing.week_start(now):%Y-%m-%d}', 'updated': now.isoformat()},
        merge=True)


async def tools():
    """The connector's tools as API tool definitions, in the MCP server's order (stable, so the cache holds)."""
    global _tools
    if _tools is None:
        listed = await srv.server.list_tools()
        _tools = [{'name': t.name, 'description': t.description or '',
                   'input_schema': getattr(t, 'input_schema', None) or getattr(t, 'inputSchema', None)} for t in listed]
        _tools.append(CHOICES_TOOL)  # last, so the connector tools' order (and the cache) stays the same
    return _tools


def clean_choices(args):
    """offer_choices' input → the option labels, or None if they aren't 2-6 short, distinct strings."""
    opts = args.get('options') if isinstance(args, dict) else None
    if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
        return None
    opts = [' '.join(o.split()) for o in opts]
    if not MAX_CHOICES >= len(opts) >= 2 or not all(0 < len(o) <= MAX_CHOICE for o in opts) or len(set(opts)) < len(opts):
        return None
    return opts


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


def coaching(standing):
    """The part of billing.standing() the chat shows: how much coaching is left this week (0-1), and the plan."""
    return {k: standing[k] for k in ('state', 'left', 'open')}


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
        it's on the waitlist before it types anything. {"open": bool, "message": the words to show when closed}.
        Also records the sign-in in app.users (name, email, when) on Postgres."""
        headers = cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        claims = verified_token(request)
        if claims is None:
            return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
        uid, db = claims['uid'], srv.store()
        if wilo_data._pg(db):  # the tracker asks this right after every sign-in: keep app.users current
            try:
                wilo_data.signed_in(db, claims, datetime.now(timezone.utc))
            except Exception as e:  # never block the chat on it
                print(f'app.users: {e!r}', flush=True)
        if may_chat(uid):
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
        if not may_chat(uid):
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
        if capped:  # the plan and this week's allowance (wilo/billing.py): tracking still works, the coach pauses
            standing = billing.standing(db, uid, now)
            if not standing['open']:
                return JSONResponse({'error': standing['message'], 'pay': standing['pay'],
                                     'coaching': coaching(standing)}, status_code=402, headers=headers)
        if not use_quota(db, uid, now):
            return fail(429, f"that's {DAILY_LIMIT} messages today; the coach is back tomorrow")
        thread = load_thread(db, uid, chat_id, now)
        if thread is None:
            return fail(404, 'chat not found; start a new one')
        chat_id, ref, ctx, history = thread
        line = screen_line(body.get('screen'))
        text = f'{line}\n{message.strip()}' if line else message.strip()
        turn_id, started = start_turn(db, uid, chat_id, now, text), time.monotonic()
        reset, linked = srv.CHAT_UID.set(uid), training.CHAT_TURN.set((chat_id, turn_id))
        try:
            new, reply, used, calls, choices = await turn(ctx, history, text)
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
        if capped:  # "coaching left this week", after this message
            out['coaching'] = coaching(billing.standing(db, uid, datetime.now(timezone.utc)))
        return JSONResponse(out, headers=headers)


# Last: mcp_server imports this module while it builds its server, so it must find add_chat_routes defined.
from wilo import mcp_server as srv  # noqa: E402
