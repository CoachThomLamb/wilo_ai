"""Lookups without Claude (#255): a message that only asks to look something up gets its answer from the data,
in a plain-text template, no LLM. The router (wilo/router.py) picks the kind with Jev; this module checks the
message in Python, builds the read proposal, and later runs the read through wilo/data.py (the same functions the
coach's MCP tools use) and fills the template.

    propose(kind, workout, c, text, today) → {'ops': [], 'read': {...}, 'say': ...} or None (Claude)
    reply(read, db, uid, today)             → the answer as text, or None when the data has nothing to say
                                              (then the message goes to Claude as before)

The kinds, from the real lookups in the chat (what Claude called to answer them):
    exercise_history  "what did I do last time on bench", "how many risers did I use on step ups"
                      (exercise_history)
    last_workout      "check my last completed workout", "I hit finish, did it save?"
                      (recent_completed / recent_workouts)
    day_workout       "what's my workout today", "what am I doing Monday", "what did I do yesterday"
                      (recent_assigned / current_workout)

Anything that asks for judgement ("should I go up?", "are you sure about 15 lbs?", "why only 135?") or for a change
("load it", "plan my week") stays with Claude: Python vetoes it whatever Jev says.
"""
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from wilo import data as wilo_data

TZ = ZoneInfo('America/Toronto')
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
KINDS = ('lookup', 'last_workout', 'day_workout', 'workout_count')
# Jev's criteria for the read intents (router.INTENT_CRITERIA takes these)
CRITERIA = {
    'lookup': 'Ask what they did before on an exercise: the weight, sets or reps last time',
    'last_workout': 'Ask to see their last finished workout, or whether it was saved after they hit Finish',
    'day_workout': 'Ask what workout is planned for a day (today, tomorrow, Monday ...) or what they did on a day',
    'workout_count': 'Ask how many workouts they have done',
}
# Judgement or a change: Claude's job, even when the message also asks to look something up.
ADVICE = re.compile(r"\b(should|shall|why|sure|how come|increas\w*|decreas\w*|bump|heavier|lighter|harder|easier|"
                    r"enough|too (?:heavy|light|much|many|few)|what happened|recommend|suggest|think|"
                    r"hurt|pain|injur\w*|instead|better|worse|wrong|mistake|accident\w*)\b", re.I)
CHANGE = re.compile(r"\b(add|drop|remove|delete|move|swap|switch|change|replace|load|plan|make|build|put|copy|"
                    r"set up|redo|split|fix|update|reopen|create|lay out|emulate|program|give me|start)\b", re.I)
LOOKUP_NAME = re.compile(r"\b(?:for|on|did|of|my last|last)\s+(?:the\s+|my\s+)?(?P<n>[a-z][\w’'\- ]{2,30}?)"
                         r"(?=\s*(?:\?|,|\.|$|\b(?:weights?|last|in|how|did|and|sets?|was)\b))", re.I)


# A lookup is asked: a question mark, or a question word.
ASKED = re.compile(r"\?|\b(what|whats|how|which|when|did i|do you see|show me|check|tell me|remind me|correct)\b", re.I)
SAVED = re.compile(r"\b(last|previous|recorded|saved|logged|completed|finish(?:ed)?|sent)\b", re.I)
ABOUT_DAY = re.compile(r"\b(workouts?|work out|doing|do|planned|plan|on|session|training|lifting)\b", re.I)
COUNT = re.compile(r"\bhow many (?:\w+ ){0,2}(?:workouts?|sessions?)\b", re.I)


def vetoed(text):
    return (bool(ADVICE.search(text) or CHANGE.search(text)) or not ASKED.search(text)
            or len(' '.join(text.split())) > 160)


# ---- days ----

def day_of(text, today):
    """The one day a lookup is about: today, tomorrow, yesterday or a weekday (the next one, or the last one when
    the message is in the past tense); today when it names none. None when it names two, or a week."""
    t = text.lower().replace('’', "'")
    if re.search(r'\bweek(end)?\b|\bmonth\b|\b\d{1,2}(st|nd|rd|th)?\b', t):
        return None   # "last week", "Nov 24": not one day we can read
    found = []
    if re.search(r'\byesterday\b', t):
        found.append(today - timedelta(days=1))
    if re.search(r'\b(tomorrow|tmrw|tmr)\b', t):
        found.append(today + timedelta(days=1))
    if re.search(r'\b(today|tonight|this morning)\b', t):
        found.append(today)
    past = re.search(r"\b(did|was|were|had|last)\b", t)
    for i, d in enumerate(DAYS):
        if re.search(rf"\b(?:{d}|{d[:3]})(?:'?s)?\b", t):
            back = (today.weekday() - i) % 7
            found.append(today - timedelta(days=back) if past else today + timedelta(days=(i - today.weekday()) % 7))
    if len(set(found)) > 1:
        return None
    return found[0] if found else today


def _day_name(d, today):
    if d == today:
        return 'Today'
    if d == today + timedelta(days=1):
        return 'Tomorrow'
    if d == today - timedelta(days=1):
        return 'Yesterday'
    return f'{d:%A %b} {d.day}'


# ---- proposals ----

def propose(kind, workout, c, text, today):
    """Jev's read intent → a read proposal, checked in Python, or None (the message goes to Claude)."""
    if kind not in KINDS or not text or vetoed(text):
        return None
    if kind == 'lookup':
        return _exercise(workout, c, text)
    if kind == 'workout_count':
        return {'ops': [], 'read': {'tool': 'workout_count'}, 'say': 'How many workouts you\'ve done'} \
            if COUNT.search(text) else None
    if kind == 'last_workout':
        if (not SAVED.search(text) or re.search(r'\b(week|today|tomorrow|yesterday|monday|tuesday|wednesday|'
                                                r'thursday|friday|saturday|sunday)\b', text, re.I)):
            return None   # not about the last one, or a day named: day_workout, or something else
        return {'ops': [], 'read': {'tool': 'last_workout'}, 'say': 'Your last workout'}
    if not ABOUT_DAY.search(text):
        return None
    d = day_of(text, today)
    if d is None or abs((d - today).days) > 7:
        return None
    return {'ops': [], 'read': {'tool': 'day_workout', 'date': d.isoformat()},
            'say': f"{_day_name(d, today)}'s workout" if d != today else "Today's workout"}


def _exercise(workout, c, text):
    from wilo import router   # router imports this module
    exercises = (workout or {}).get('exercises') or []
    typed = next((m['n'].strip() for m in LOOKUP_NAME.finditer(text)
                  if not set(m['n'].lower().split()) & {'time', 'i', 'it', 'week', 'workout', 'today', 'session'}), '')
    ex = router.match(typed, exercises) if typed else None
    if not ex and c.get('exercise'):
        ex = router.match(c['exercise'], exercises)
        if ex and not router._mentioned(ex['name'], text):
            ex = None   # Jev always picks one; only take it when the message names it
    name = ex['name'] if ex else typed
    if not name or re.fullmatch(r'(it|that|this|these|those|them)', name, re.I):
        return None
    return {'ops': [], 'read': {'tool': 'exercise_history', 'name': name}, 'say': f"What you did last time on {name}"}


# ---- answers: the read, through wilo/data.py, into a template ----

def reply(read, db, uid, today):
    """Run a read proposal's lookup and answer in plain text, or None when there's nothing to show (then Claude)."""
    tool = (read or {}).get('tool')
    if tool == 'exercise_history':
        return _history(db, uid, read.get('name', ''), today)
    if tool == 'last_workout':
        return _last(db, uid, today)
    if tool == 'day_workout':
        return _day(db, uid, datetime.fromisoformat(read['date']).date(), today)
    if tool == 'workout_count':
        return _how_many(db, uid, today)
    return None


def _date(w):
    d = str(w.get('assignedFor') or w.get('finishedAt') or '')[:10]
    try:
        return datetime.fromisoformat(d).date()
    except ValueError:
        return None


def _when(d, today):
    if d is None:
        return ''
    if d == today:
        return 'today'
    if d == today - timedelta(days=1):
        return 'yesterday'
    return f'{d:%a %b} {d.day}'


def _finished_at(w):
    try:
        t = datetime.fromisoformat(str(w['finishedAt']).replace('Z', '+00:00')).astimezone(TZ)
    except (KeyError, ValueError):
        return ''
    return f' at {t:%-I:%M %p}'.replace('AM', 'am').replace('PM', 'pm')


def _timed(w):
    return {e.get('exId'): e.get('timed') for e in w.get('exercises', [])}


def _done(e, timed=None):
    return [s for s in e.get('sets', []) if s.get('done')]


def _fmt(sets, timed, label=None):
    """data._sets, with a set's custom value in brackets and named ('[Risers 3]') when the exercise names it."""
    tag = lambda c: f"[{label} {c}]" if label else f"[{c}]"
    return wilo_data._sets([{**x, 'custom': tag(x['custom'])} if x.get('custom') else x for x in sets], timed)


def _done_line(e, timed):
    done = _done(e)
    return f"{e['name'].strip()} {_fmt(done, timed, e.get('custom_name'))}{wilo_data._note(e)}" if done else None


def _history(db, uid, name, today):
    rows = wilo_data.history(db, uid, name, 3)
    if not rows:
        return None
    dates = {w['docId']: w for w in wilo_data.workouts(db, uid)}
    lines = []
    for r in rows:
        w = dates.get(r['docId'], {})
        entry = next((e for e in w.get('log', []) if e.get('name') == r['name']), {})   # history has no note
        timed = _timed(w).get(entry.get('exId'), entry.get('timed'))
        done = [s for s in r['sets'] if s.get('done')]
        when = _when(_date(w), today) or 'undated'
        label = r.get('custom_name')
        if done:
            lines.append(f"{when} ({r['workout']}): {_fmt(done, timed, label)}{wilo_data._note(entry)}")
        elif any(s.get('lbs') not in (None, '') or s.get('reps') not in (None, '') for s in r['sets']):
            lines.append(f"{when} ({r['workout']}): {_fmt(r['sets'], timed, label)}, not checked off")
        if len(lines) == 2 and done:
            break
    if not lines:
        return None
    head = rows[0]['name'].strip()
    return f"{head}, last time {lines[0]}" + (f"\nBefore that, {lines[1]}" if len(lines) > 1 else '')


def _lines(w):
    """One line per exercise. Planned: the plan. Done: what was done, then what wasn't. In progress: the plan, and
    what's done so far."""
    timed = _timed(w)
    if w.get('status') == 'planned':
        return [f"{e['name'].strip()} {_fmt(e.get('sets', []), e.get('timed'), e.get('custom_name'))}"
                for e in w.get('exercises', [])]
    if w.get('status') == 'done':
        kept = [e for e in w.get('log', []) if not e.get('removed')]
        out = [ln for e in kept if (ln := _done_line(e, timed.get(e.get('exId'), e.get('timed'))))]
        skipped = [e['name'].strip() for e in kept if not _done(e)]
        return out + (['Not done: ' + ', '.join(skipped)] if skipped else [])
    log = {e.get('exId'): e for e in w.get('log', [])}
    out = []
    for e in w.get('exercises', []):
        t, mine = e.get('timed'), log.pop(e.get('exId'), None)
        line = f"{e['name'].strip()} {_fmt(e.get('sets', []), t, e.get('custom_name'))}"
        if mine and mine.get('removed'):
            line += ' (removed)'
        elif mine and _done(mine):
            line += f" | done {_fmt(_done(mine), t, mine.get('custom_name'))}"
        out.append(line)
    for e in log.values():   # exercises the user added in the tracker
        if not e.get('removed') and (ln := _done_line(e, e.get('timed'))):
            out.append(ln + ' (added)')
    return out


def _count(w):
    return sum(len(_done(e)) for e in w.get('log', []) if not e.get('removed'))


def _last(db, uid, today):
    ws = wilo_data.workouts(db, uid)
    last = next((w for w in ws if w.get('status') == 'done'), None)
    going = next((w for w in ws if w.get('status') == 'in progress'), None)
    if not last and not going:
        return None
    out = []
    if last:
        n = _count(last)
        out.append(f"{last.get('name', 'Workout')}, {_when(_date(last), today)}: saved as done{_finished_at(last)}, "
                   f"{n} set{'s' if n != 1 else ''} logged.")
        out += _lines(last)
    if going and (_date(going) or today) >= today - timedelta(days=1) and (
            not last or wilo_data.when(going) > wilo_data.when(last)):
        n = _count(going)
        out.append(f"{going.get('name', 'Workout')} ({_when(_date(going), today)}) is still in progress, "
                   f"{n} set{'s' if n != 1 else ''} logged so far: tap Finish to save it.")
    return '\n'.join(out) or None


def _day(db, uid, d, today):
    ws = [w for w in wilo_data.workouts(db, uid) if _date(w) == d]
    name = _day_name(d, today)
    if not ws:
        if d < today:
            return f"Nothing logged for {name.lower() if name in ('Today', 'Yesterday') else name}."
        nxt = min((w for w in wilo_data.workouts(db, uid, 'planned') if (_date(w) or d) > d),
                  key=lambda w: _date(w), default=None)
        return (f"Nothing planned for {name.lower() if name in ('Today', 'Tomorrow') else name}."
                + (f" Next planned: {nxt.get('name', 'a workout')}, {_when(_date(nxt), today)}." if nxt else ''))
    out = []
    for w in sorted(ws, key=lambda w: {'in progress': 0, 'planned': 1, 'done': 2}.get(w.get('status'), 3)):
        status = {'planned': '', 'in progress': ' (in progress)', 'done': ' (done)'}.get(w.get('status'), '')
        out.append(f"{name}: {w.get('name', 'Workout')}{status}")
        out += [f'- {ln}' for ln in _lines(w)]
    return '\n'.join(out) or None


def _how_many(db, uid, today):
    done = [w for w in wilo_data.workouts(db, uid, 'done') if _date(w)]
    if not done:
        return None
    dates = sorted(_date(w) for w in done)
    recent = sum(d > today - timedelta(days=28) for d in dates)
    return (f"You've finished {len(done)} workout{'s' if len(done) != 1 else ''} since {_when(dates[0], today)}, "
            f"{recent} in the last 4 weeks. The last one: {_when(dates[-1], today)}.")
