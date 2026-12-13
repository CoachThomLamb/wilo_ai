"""offer_choices (#246) and choices that carry their action (#255).

Claude offers tap buttons with offer_choices. A plain option is a label: a tap sends it as the user's next message
and Claude answers it, a full model turn. An option can also carry `run`, the change_workout / assign_workout calls it
stands for, written by Claude when it offers. A tap on that option makes those calls here, with the uid /chat
verified, through the same MCP tools Claude calls, and answers without a model call. Anything else (typed text, a
plain option, a call that fails its dry run) goes to Claude as before.

    option: "No thanks"
          | {"label": "Yes, 3×6@85", "run": [{"tool": "change_workout", "input": {"doc_id", "ops"}}], "reply"?: "..."}

Shared with the router's chips (POST /chat/apply): run_calls(calls) makes a list of {tool, input} calls with the
current CHAT_UID, dry run first, so nothing is written unless every call passes.

Stored turn for a tap (the chat replays as Claude would have seen it):
    user:      [tool_result for the offer: what the tap ran and its results, text: the tapped label]
    assistant: [text: the reply shown]
"""

import json

CHOICES = 'offer_choices'
MAX_CHOICES, MAX_CHOICE = 6, 60
RUNNABLE = ('change_workout', 'assign_workout')  # writes on the workout plan; lookups still need Claude to read
MAX_RUN = 5
DONE = 'Done.'
SHOWN = 'Shown to the user as buttons. Their answer is their next message.'

# Kept short: every chat call carries it (about 100 tokens more than plain labels, 2026-12-13).
TOOL = {
    'name': CHOICES,
    'description': ('Shows short options as tap buttons under your message in the tracker chat. A tap sends that '
                    "option's label as the user's next message; the user can still type instead. Calling it ends "
                    'your turn: their answer comes back as their next message. An option with run makes those '
                    f'{" / ".join(RUNNABLE)} calls (write=true) on tap, without you, and shows reply '
                    f'(default "{DONE}") as your message; results come back in this tool\'s result. If a call fails '
                    'its dry run, nothing is written and the tap comes to you.'),
    'input_schema': {
        'type': 'object',
        'properties': {
            'options': {'type': 'array', 'minItems': 2, 'maxItems': MAX_CHOICES, 'items': {'type': ['string', 'object']},
                        'description': 'Buttons in order: "label", or {"label", "run": [{"tool", "input"}], "reply"?}.'},
            'question': {'type': 'string', 'description': 'Shown as your message if you wrote no text with it.'},
        },
        'required': ['options'],
    },
}


def _label(s):
    return ' '.join(s.split()) if isinstance(s, str) else None


def _run(o):
    """An option's run as [{tool, input}], None when it has none, False when it's malformed."""
    if isinstance(o, str):
        return None
    calls = o.get('run')
    if not isinstance(calls, list) or not 0 < len(calls) <= MAX_RUN:
        return False
    if not all(isinstance(c, dict) and c.get('tool') in RUNNABLE and isinstance(c.get('input'), dict) for c in calls):
        return False
    return [{'tool': c['tool'], 'input': c['input']} for c in calls]


def options(args):
    """offer_choices' input → [(label, run or None)], or None if the options aren't 2-6 short, distinct labels or a
    run is malformed."""
    opts = args.get('options') if isinstance(args, dict) else None
    if not isinstance(opts, list) or not all(isinstance(o, (str, dict)) for o in opts):
        return None
    out = [(_label(o if isinstance(o, str) else o.get('label')), _run(o)) for o in opts]
    labels = [label for label, _ in out]
    if not MAX_CHOICES >= len(out) >= 2 or not all(label and len(label) <= MAX_CHOICE for label in labels):
        return None
    if len(set(labels)) < len(labels) or any(run is False for _, run in out):
        return None
    return out


def clean(args):
    """offer_choices' input → the button labels the tracker shows, or None (see options)."""
    opts = options(args)
    return [label for label, _ in opts] if opts else None


def tapped(history, message):
    """The offer the user just answered by tapping an option that carries a run: (offer's tool_use, option's run,
    reply), else None. Only when the last stored message is Claude's offer, so an old offer can't be tapped again."""
    last = history[-1] if history else None
    if not last or last['role'] != 'assistant' or not isinstance(last['content'], list):
        return None
    offers = [b for b in last['content'] if b.get('type') == 'tool_use' and b.get('name') == CHOICES]
    if not offers:
        return None
    offer = offers[-1]
    pick = _label(message)
    for o, (label, run) in zip(offer['input']['options'], options(offer['input']) or []):
        if label == pick and run:
            reply = o.get('reply') if isinstance(o.get('reply'), str) and o['reply'].strip() else DONE
            return offer, run, reply.strip()
    return None


async def _call(tool, args):
    """One MCP tool call → its result as a dict ({ok: False, errors} when it raised or answered with an error)."""
    from wilo import mcp_server as srv
    try:
        res = await srv.server.call_tool(tool, args)
    except Exception as err:
        return {'ok': False, 'errors': [str(err)]}
    out = getattr(res, 'structured_content', None)
    if out is None:
        text = ''.join(getattr(c, 'text', '') for c in res.content)
        try:
            out = json.loads(text)
        except ValueError:
            out = {'ok': not res.is_error, 'text': text}
    if res.is_error:
        out = {**out, 'ok': False} if isinstance(out, dict) else {'ok': False, 'errors': [str(out)]}
    return out


async def run_calls(calls):
    """Make [{tool, input}] for the current CHAT_UID (set by the caller): every call as a dry run first; only if all
    pass, each with write=true. Returns (ok, results: one per call, the write's result, or the dry runs' on a
    failed check). A write that fails after the dry runs passed (the workout changed in between) stops there."""
    if not calls or not all(c.get('tool') in RUNNABLE and isinstance(c.get('input'), dict) for c in calls):
        return False, [{'ok': False, 'errors': [f'calls must be {{tool, input}} with tool in {list(RUNNABLE)}']}]
    dry = [await _call(c['tool'], {**c['input'], 'write': False}) for c in calls]
    if not all(r.get('ok') for r in dry):
        return False, dry
    done = []
    for c in calls:
        done.append(await _call(c['tool'], {**c['input'], 'write': True}))
        if not done[-1].get('ok'):
            return False, done
    return True, done


async def tap_turn(history, message, text):
    """A tap on an option with a run → the same (new messages, reply, tools used, calls, choices) as chat.turn(), with
    no model call; None when it isn't one, or its calls fail the dry run (then Claude answers as before)."""
    hit = tapped(history, message)
    if hit is None:
        return None
    offer, run, reply = hit
    ok, results = await run_calls(run)
    if not ok and not any(r.get('ok') and not r.get('dryRun') for r in results):
        return None  # nothing written: Claude takes the message as it would have
    ran = [{'tool': c['tool'], 'result': r} for c, r in zip(run, results)]
    if not ok:
        reply = "Only part of that went through. Tell me and I'll sort it out."
    owed = [{'type': 'tool_result', 'tool_use_id': b['id'],
             'content': json.dumps({'tapped': _label(message), 'ran': ran}) if b is offer else SHOWN}
            for b in history[-1]['content'] if b.get('type') == 'tool_use']
    new = [{'role': 'user', 'content': owed + [{'type': 'text', 'text': text}]},
           {'role': 'assistant', 'content': [{'type': 'text', 'text': reply}]}]
    return new, reply, [c['tool'] for c in run], [], None


def mark_route(db, uid, turn_id):
    """Postgres: a tap that ran without Claude is a 'rules' turn (traces.turns.route), rule 'choice'."""
    if turn_id is not None:
        db.execute("UPDATE traces.turns SET route = 'rules', route_rule = 'choice' WHERE id = %s AND uid = %s",
                   [turn_id, uid])
