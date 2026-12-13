"""A tap runs the tool (#254): a change shown in the chat as a chip, saved by a tap, with no Claude call.

Two kinds of chip, one shape: {"tool": "change_workout", "args": {"doc_id", "ops"}, "say": "Drop Seated rows?",
"rule": "..."}.
  - The router's (#255, WILO_ROUTER): the user typed one clear change; wilo/router.py worked it out. Shown with an
    "Ask Wilo" chip that sends the message on to Claude instead.
  - Claude's own offer: a turn that ends on a successful dry run of a write tool (change_workout, assign_workout,
    ...) has those exact arguments ready. offer() turns them into a chip; the tap saves them instead of a "yes"
    that costs a whole second Claude turn.

POST /chat/apply (wilo/chat.py) runs the chip's tool with write=True through the MCP server, the same call Claude
makes, as the signed-in user. The turn is stored in the chat (so Claude knows it happened) and in traces.turns with
route='rules' (so cost reports count it as a turn Claude didn't answer).
"""
import json

# Tools whose writes are dry runs unless write=True: a dry run's arguments are a ready-made change.
WRITE_TOOLS = ('change_workout', 'assign_workout', 'update_profile', 'reopen_workout', 'delete_workout')
SAY = {'change_workout': 'Yes, save it', 'assign_workout': 'Yes, save it', 'update_profile': 'Yes, save it',
       'reopen_workout': 'Yes, reopen it', 'delete_workout': 'Yes, delete it'}
# Added to those tools' descriptions in the tracker chat only (not the connector): what the tracker does with a dry
# run. Like offer_choices' description, it says what happens, never when to do it (that is coach.md's business).
NOTE = (' In the tracker chat, if your turn ends after a dry run that passed, the user sees a button under your '
        'message; tapping it saves exactly that dry run (write=True) without another message to you.')
MAX_ARGS = 60_000   # characters of JSON: a week of plans fits; anything bigger isn't a chip


def _ok(result):
    try:
        r = json.loads(result) if isinstance(result, str) else result
    except (TypeError, ValueError):
        return False
    return isinstance(r, dict) and r.get('ok') is True and r.get('dryRun') is True


def saved(result):
    """Did a write=True call save? Its result is {"ok": true, ...} without dryRun."""
    try:
        r = json.loads(result) if isinstance(result, str) else result
    except (TypeError, ValueError):
        return False
    return isinstance(r, dict) and r.get('ok') is True and not r.get('dryRun')


def offer(messages):
    """A turn's new messages → the chip for the change it offered, or None. The offer is the turn's last call to a
    write tool, when that call was a dry run that passed (and nothing saved it after). Calls to other tools after
    it don't matter; a failed dry run, or a write, cancels it."""
    results = {}
    for m in messages:
        if m.get('role') == 'user' and isinstance(m.get('content'), list):
            for b in m['content']:
                if isinstance(b, dict) and b.get('type') == 'tool_result':
                    results[b.get('tool_use_id')] = (b.get('content'), b.get('is_error'))
    last = None
    for m in messages:
        if m.get('role') != 'assistant' or not isinstance(m.get('content'), list):
            continue
        for b in m['content']:
            if not isinstance(b, dict) or b.get('type') != 'tool_use' or b.get('name') not in WRITE_TOOLS:
                continue
            args = b.get('input') if isinstance(b.get('input'), dict) else {}
            content, failed = results.get(b.get('id'), (None, True))
            if args.get('write') or failed or not _ok(content):
                last = None
            else:
                last = {'tool': b['name'], 'args': {k: v for k, v in args.items() if k != 'write'}}
    if not last or len(json.dumps(last['args'])) > MAX_ARGS:
        return None
    return {**last, 'say': SAY[last['tool']], 'rule': 'offer:' + last['tool']}


def from_proposal(prop, doc_id):
    """A router proposal (wilo/router.py) → a chip, or None for one that isn't a change (a lookup)."""
    if not prop or not prop.get('ops') or prop.get('read'):
        return None
    return {'tool': 'change_workout', 'args': {'doc_id': doc_id, 'ops': prop['ops']}, 'say': prop['say'],
            'rule': prop.get('rule') or 'router'}


def clean(chip):
    """A chip as the tracker sends it back → (tool, args, say, rule), or None. The tool runs as the signed-in user
    whatever the arguments say, so this only checks the shape: a write tool, an args object, a short label."""
    if not isinstance(chip, dict) or chip.get('tool') not in WRITE_TOOLS or not isinstance(chip.get('args'), dict):
        return None
    say, rule = chip.get('say'), chip.get('rule')
    if not isinstance(say, str) or not 0 < len(say.strip()) <= 200 or len(json.dumps(chip['args'])) > MAX_ARGS:
        return None
    rule = rule if isinstance(rule, str) and len(rule) <= 80 else 'tap'
    return chip['tool'], {k: v for k, v in chip['args'].items() if k != 'write'}, ' '.join(say.split()), rule


def done_text(say, ok):
    """What Wilo says after a tap: "Done: Drop Seated rows." / "Saved." / the failure."""
    if not ok:
        return "That didn't save: the workout has changed since. Ask Wilo instead."
    say = say.strip().rstrip('?').strip()
    return 'Saved.' if say.lower().startswith('yes') else f'Done: {say}.'


def tap_messages(owed, said, tool, args, result, reply):
    """The tap as chat messages, so Claude's next turn knows what was saved: the user's line (what they typed or
    tapped) with a tracker note saying the app saved it, then Wilo's reply. A note, not a made-up tool call: Claude
    would take a tool call in its own turn for its own doing."""
    note = (f'[Tracker app, not typed by the user: the app showed this as a button and the user tapped it, so the app '
            f'saved it without asking you: {tool} {json.dumps({**args, "write": True})} → {result}]')
    text = f'{said}\n{note}'
    return [{'role': 'user', 'content': owed + [{'type': 'text', 'text': text}] if owed else text},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': reply}]}]
