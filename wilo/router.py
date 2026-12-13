"""The router in front of the coach (#255): a message that asks for one clear change to the workout on screen
becomes that change, worked out in Python, shown as a chip; the tap makes it (#254). Anything else goes to Claude.

    route(text, workout, today)                   rules only: regular patterns ("drop seated rows")
    route(text, workout, today, classify=jev)     then a classifier for the messy ones (jev_classifier, or
                                                  haiku_classifier); Python still checks every name and
                                                  number against the workout

A proposal: {"ops": [...change_workout ops...], "say": "Drop Seated rows?", "rule": "remove", "meta": {...}}.
None means "not sure": the message goes to Claude as today. A miss costs a fraction of a cent, a wrong
proposal costs a tap on "No", so the router only answers when the message names one change and every name in it
matches the workout. It never writes.

workout: {"docId", "name", "assignedFor", "exercises": [{"exId", "name", "sets": [{lbs, reps, custom?}] | n}]}
"""
import difflib
import json
import os
import re
from datetime import date, timedelta

from wilo import router_read

HAIKU = os.environ.get('WILO_ROUTER_MODEL', 'claude-haiku-5-5')
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
ORDINALS = {'first': 0, 'second': 1, 'third': 2, 'fourth': 3, 'fifth': 4, '1st': 0, '2nd': 1, '3rd': 2, '4th': 3}
MATCH = 0.72   # how close a typed name must be to an exercise's name


# ---- names ----

def _norm(s):
    s = re.sub(r"[^a-z0-9 ]", ' ', s.lower().replace('’', "'").replace("'", ''))
    words = [w[:-1] if len(w) > 3 and w.endswith('s') and not w.endswith('ss') else w for w in s.split()]
    return ' '.join(w for w in words if w not in ('the', 'a', 'my', 'those', 'that', 'these', 'this'))


def match(phrase, exercises):
    """The one exercise a typed name means, or None when nothing is close or two are about as close."""
    p = _norm(phrase)
    if not p:
        return None
    scored = []
    for ex in exercises:
        n = _norm(ex['name'])
        score = difflib.SequenceMatcher(None, p, n).ratio()
        if p == n or (len(p) >= 4 and f' {p} ' in f' {n} '):   # "curls" for "Barbell curls", not the reverse
            score = max(score, 0.95)
        scored.append((score, ex))
    scored.sort(key=lambda t: -t[0])
    if not scored or scored[0][0] < MATCH:
        return None
    if len(scored) > 1 and scored[1][0] > scored[0][0] - 0.08:
        return None
    return scored[0][1]


def _sets(ex):
    s = ex.get('sets', [])
    return [dict(x) for x in s] if isinstance(s, list) else [{} for _ in range(int(s or 0))]


def _index(ex, exercises):
    return next(i for i, e in enumerate(exercises) if e['exId'] == ex['exId'])


def _day(word, today):
    """'tomorrow' / 'friday' / '2026-12-14' → a date after today (a weekday means the next one), or None."""
    w = word.lower().strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', w):
        return date.fromisoformat(w)
    if w == 'today':
        return today
    if w == 'tomorrow':
        return today + timedelta(days=1)
    w = re.sub(r'^(next|this) ', '', w)
    for i, d in enumerate(DAYS):
        if w in (d, d[:3]):
            return today + timedelta(days=(i - today.weekday() - 1) % 7 + 1)
    return None


# ---- the changes, each from checked parts ----

def remove(w, ex):
    return {'ops': [{'op': 'remove', 'exId': ex['exId']}], 'say': f"Drop {ex['name']}?"}


NOT_A_NAME = re.compile(r"\b(i|im|i’m|it|its|that|this|those|them|all|me|my|you|we|what|which|so|then|did|do|was|"
                        r"were|is|are|reflect|update|like|just|instead|each|side|reps?|sets?|lbs?|pounds|seconds|"
                        r"exercise|workout|ones)\b|\d|^one$|^one (?:of|more|for|with)\b", re.I)


def _plausible(name):
    """Could this be an exercise's name ("hammer curls"), not a stretch of talk ("all that in", "like si")?"""
    words = name.split()
    return (0 < len(words) <= 6 and len(name) <= 60 and len(words[-1]) >= 3 and not NOT_A_NAME.search(name)
            and not re.match(r'(?:after|before|between|with|at|for|to|in|and|or|but)\b', name, re.I))


def _same_name(a, b):
    """"curls" for "Barbell curls": the new name says nothing the old one doesn't. "Barbell bench press" for
    "Dumbbell bench press" is a real swap."""
    a, b = _norm(a).split(), _norm(b).split()
    return not a or set(a) <= set(b)


def replace(w, ex, new_name):
    new_name = new_name.strip().rstrip('.!')
    if not new_name or _same_name(new_name, ex['name']) or not _plausible(new_name):
        return None
    sets = [{'lbs': '', 'reps': s.get('reps', 10), **({'custom': s['custom']} if s.get('custom') else {})}
            for s in _sets(ex)] or [{'lbs': '', 'reps': 10}] * 3
    name = new_name[0].upper() + new_name[1:]
    return {'ops': [{'op': 'replace', 'exId': ex['exId'], 'exercise': {'name': name, 'sets': sets}}],
            'say': f"Swap {ex['name']} for {name}?"}


def weight(w, ex, lbs):
    sets = _sets(ex)
    if not sets or not 0 <= lbs <= 2000:
        return None
    lbs = int(lbs) if float(lbs).is_integer() else lbs
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': [{**s, 'lbs': lbs} for s in sets]}}],
            'say': f"{ex['name']} at {lbs} lbs?"}


def add_sets(w, ex, n=1):
    sets = _sets(ex)
    if not 1 <= n <= 5:
        return None
    last = dict(sets[-1]) if sets else {'lbs': '', 'reps': 10}
    last.pop('done', None)
    word = 'a set' if n == 1 else f'{n} sets'
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': sets + [last] * n}}],
            'say': f"Add {word} to {ex['name']}?"}


def drop_sets(w, ex, n=1):
    sets = _sets(ex)
    if not 1 <= n < len(sets):
        return None
    word = 'a set' if n == 1 else f'{n} sets'
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': sets[:-n]}}],
            'say': f"{word.capitalize()} less on {ex['name']}?"}


def drop_set(w, ex, k):
    """"remove set 4 from calf raise": that one set out, the others as they are."""
    sets = _sets(ex)
    k = k.lower()
    order = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth']
    i = (len(sets) - 1 if k == 'last' else order.index(k) if k in order else int(k[0]) - 1 if k[0].isdigit()
         else WORD_NUMBERS[k] - 1)
    if not 0 <= i < len(sets) or len(sets) < 2:
        return None
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': sets[:i] + sets[i + 1:]}}],
            'say': f"Remove set {i + 1} of {ex['name']}?"}


def move(w, ex, to, where):
    exercises = w['exercises']
    if not 0 <= to < len(exercises) or to == _index(ex, exercises):
        return None
    return {'ops': [{'op': 'move', 'exId': ex['exId'], 'to': to}], 'say': f"Move {ex['name']} {where}?"}


def move_next_to(w, ex, other, after):
    if other['exId'] == ex['exId']:
        return None
    rest = [e for e in w['exercises'] if e['exId'] != ex['exId']]
    to = _index(other, rest) + (1 if after else 0)
    return move(w, ex, to, f"{'after' if after else 'before'} {other['name']}")


def reschedule(w, day):
    if day is None or day.isoformat() == w.get('assignedFor'):
        return None
    name = w.get('name') or 'this workout'
    return {'ops': [{'op': 'workout', 'assignedFor': day.isoformat()}], 'say': f"Move {name} to {day:%A %b %-d}?"}


# ---- rules: one regular sentence, one change ----

EX = r'(?:the )?(?P<ex>[\w’\'\- ]+?)'
SET_N = r'\d|one|two|three|four|five|six|first|second|third|fourth|fifth|sixth|last|1st|2nd|3rd|4th|5th|6th'
POLITE = r'(?:,?\s*(?:please|pls|for me|today|instead))*[.!]*'
RULES = [
    ('remove', rf'(?:drop|remove|delete|skip|lose|cut|ditch|nix|scrap|get rid of) {EX}{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: remove(w, ex))),
    ('remove', rf'take {EX} out{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: remove(w, ex))),
    ('weight', rf'(?:change|set|make|put|bump|drop|up|lower|raise) {EX}(?: weight)? to (?P<n>\d+(?:\.\d+)?)(?: ?(?:lbs?|pounds))?{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: weight(w, ex, float(m['n'])))),
    ('weight', rf'{EX} (?:at|@|to) (?P<n>\d+(?:\.\d+)?)(?: ?(?:lbs?|pounds))?{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: weight(w, ex, float(m['n'])))),
    ('add_sets', rf'add (?P<k>a|one|another|an extra|1|2|3|two|three) (?:more |extra )?sets? (?:to|on|of|for) {EX}{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: add_sets(w, ex, _count(m['k'])))),
    ('drop_sets', rf'(?:drop|remove|take off|cut|lose) (?P<k>a|one|1|2|two) sets? (?:from|of|on|off) {EX}{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: drop_sets(w, ex, _count(m['k'])))),
    ('replace', rf'(?:change|switch|swap|replace|sub|substitute) {EX} (?:to|for|with|into|out for) (?P<new>[\w’\'\- ]+?){POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: replace(w, ex, m['new']))),
    ('move', rf'(?:move|put|do) {EX} (?P<rel>after|before) (?:the )?(?P<other>[\w’\'\- ]+?){POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: _with({'ex': m['other']}, w,
                                                  lambda o: move_next_to(w, ex, o, m['rel'] == 'after')))),
    ('move', rf'(?:move|put|do) {EX} (?:to )?where (?:the )?(?P<other>[\w’\'\- ]+?) (?:is|are|was|were|used to be){POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: _with({'ex': m['other']}, w, lambda o: _to_where(w, ex, o)))),
    ('drop_set', rf'(?:drop|remove|delete|take off|get rid of|lose|cut) (?:the )?(?:(?:set|step) (?:number |#)?(?P<k>{SET_N})|(?P<k2>{SET_N}) (?:set|step)) (?:from|of|on|in|off) {EX}{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: drop_set(w, ex, m['k'] or m['k2']))),
    ('move', rf'(?:move|put|do) {EX} (?:to )?(?:the )?(?P<pos>first|second|third|fourth|1st|2nd|3rd|4th|last|end|next)(?: one)?{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: _position(w, ex, m['pos']))),
    ('reschedule', rf'(?:move|push|switch|change|bump) (?:this|it|the workout|this workout|today\'?s workout|today|the session)(?: workout)? to (?P<day>today|tomorrow|(?:next |this )?\w+day|\d{{4}}-\d{{2}}-\d{{2}}){POLITE}',
     lambda w, m, t: reschedule(w, _day(m['day'], t))),
]
PRE = r"(?:(?:ok|okay|ya|yeah|yes|so|and|also|then|actually|let'?s|can you|could you|please|pls|just|now),?\s+)*"
RULES = [(name, re.compile(PRE + rx, re.I), build) for name, rx, build in RULES]


def _to_where(w, ex, other):
    """"move X to where Y is": X takes Y's place, Y and what follows move down one."""
    if other['exId'] == ex['exId']:
        return None
    return move(w, ex, _index(other, w['exercises']), f"to where {other['name']} is")


def _count(k):
    return {'a': 1, 'an extra': 1, 'one': 1, 'another': 1, 'two': 2, 'three': 3}.get(k.lower()) or int(k)


def _with(m, w, build):
    ex = match(m['ex'], w['exercises'])
    return build(ex) if ex else None


def _position(w, ex, pos):
    pos = pos.lower()
    n = len(w['exercises'])
    if pos in ('last', 'end'):
        return move(w, ex, n - 1, 'to the end')
    if pos == 'next':
        return None   # needs where the user is in the workout: the tracker's screen line, later
    return move(w, ex, ORDINALS[pos], f'to {pos}')


def rules(text, workout, today):
    t = ' '.join(text.split())
    if len(t) > 90 or re.search(r'\b(and|also|then|but)\b|[?;]|\.\s+\S', t, re.I):
        return None   # more than one thing, or a question: the coach's job
    for name, rx, build in RULES:
        m = rx.fullmatch(t)
        if m:
            out = build(workout, m, today)
            if out:
                return {**out, 'rule': name}
    return None


# ---- the classifier, for what the rules don't catch ----

INTENTS = ['remove', 'replace', 'weight', 'add_sets', 'drop_sets', 'move_after', 'move_before', 'move_to',
           'reschedule', 'none']
SCHEMA = {
    'type': 'object',
    'properties': {
        'intent': {'type': 'string', 'enum': INTENTS},
        'exercise': {'type': 'string', 'description': "the workout's exercise the change is about, as listed"},
        'other': {'type': 'string', 'description': 'replace: the new exercise; move_after/move_before: the '
                                                   'listed exercise it goes next to'},
        'number': {'type': 'number', 'description': 'weight: lbs; add_sets/drop_sets: how many; move_to: '
                                                    'position, 1 = first'},
        'day': {'type': 'string', 'description': 'reschedule: YYYY-MM-DD'},
    },
    'required': ['intent', 'exercise', 'other', 'number', 'day'],
    'additionalProperties': False,
}
PROMPT = """You turn one message from a lifter, typed or dictated mid-workout, into a single edit of their workout,
or "none". Dictation garbles names ("meadows rose" is Meadows rows), so map names to the listed exercises.

Answer "none" unless the message asks for exactly one of these edits, clearly enough to make without asking:
remove an exercise; replace one with another; set its weight for every set; add or drop sets; move it after or
before another, or to a position; move the whole workout to another day. A question, a report of what they did,
a confirmation like "yes", two or more edits, or an edit not in this list is "none".
Fields that don't apply: "" or 0."""


def haiku_classifier(client):
    """A classify(text, workout, today) → intent dict, from one Haiku call (~0.02¢)."""
    def classify(text, workout, today):
        listed = '\n'.join(f"{i + 1}. {e['name']}" for i, e in enumerate(workout['exercises']))
        r = client.messages.create(
            model=HAIKU, max_tokens=1024, system=PROMPT, output_config={'effort': 'low', 'format': {
                'type': 'json_schema', 'schema': SCHEMA}},
            messages=[{'role': 'user', 'content': f"Today: {today:%A %Y-%m-%d}\nWorkout: {workout.get('name') or ''}"
                                                  f"\n{listed}\n\nMessage: {text}"}])
        out = json.loads(next(b.text for b in r.content if b.type == 'text'))
        out['_usage'] = r.usage.model_dump() if hasattr(r.usage, 'model_dump') else {}
        return out
    return classify


JEV = os.environ.get('WILO_JEV_MODEL', 'jev-1.14.0')   # pinned: thresholds are tuned to a version
JEV_URL = 'https://api.typesafe.ai/v1/systemone'
SURE = float(os.environ.get('WILO_JEV_SURE', 0.4))   # below this a Jev answer goes to Claude (0.3-0.6 swept on the real
# messages, 2026-12-13: 0.4 drops 3 false alarms for no loss; Python's checks do the rest)
INTENT_CRITERIA = {
    'remove': 'Take one exercise out of the workout',
    'replace': 'Swap one exercise for a different exercise',
    'weight': 'Change the weight of one exercise',
    'scheme': 'Change the sets and reps of one exercise (3x10, 5 sets of 3, 12 reps each)',
    'add_sets': 'Add sets to one exercise',
    'drop_sets': 'Take sets off one exercise',
    'add': 'Add a new exercise that is not in the workout yet',
    'move_after': 'Move one exercise to right after another exercise',
    'move_before': 'Move one exercise to right before another exercise',
    'move_to': 'Move one exercise to a numbered position (first, second, last ...)',
    'reschedule': 'Move the whole workout to another day',
    'log': 'Report sets already done (weights, reps) so they get recorded',
    **router_read.CRITERIA,   # lookups: lookup, last_workout, day_workout, workout_count
    'other': 'Anything else: advice, planning a workout, a question that needs judgement, a yes/no reply, chat',
}
WORD_NUMBERS = {'one': 1, 'a': 1, 'another': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6}
NUM = r'\d+(?:\.\d+)?'
NUMBER = re.compile(rf'({NUM})')
STOP = r'(?=\s*(?:\d|(?<![a-z])x\b|@|\b(?:with|at|for|after|before|between|in between|into|to|put|on each|each|please)\b|[,.:;!?]|$))'
SWAP_TO = re.compile(rf"\b(?:to|for|with|into)\s+(?:an?\s+|the\s+|some\s+)?(?P<n>[a-z][\w’'\- ]{{2,40}}?){STOP}", re.I)
ADD_NAME = re.compile(rf"\badd(?:ing)?:?\s+(?:in\s+)?(?:(?:an?|any|some|the|a couple(?: of)?|\d+|one|two|three|four|five"
                      rf"|\d+\s*[x×]\s*\d+)\s+)?(?:(?:more|extra|new)\s+)?(?:sets?\s+of\s+)?(?:planned\s+)?"
                      rf"(?P<n>[a-z][a-z’'\- ]{{2,50}}?){STOP}", re.I)


def _n(x):
    return int(x) if float(x).is_integer() else x


def scheme_of(text):
    """'3x10 @ 115', '5 sets of 3 reps', '12 reps each', 'with 15,17.5,17.5' → {sets?, reps?, lbs: [..]?}."""
    t = text.lower().replace('×', 'x')
    w = '|'.join(WORD_NUMBERS)
    out = {}
    m = re.search(r'\b(\d+)\s*x\s*(\d+)\b', t) or re.search(rf'\b(\d+|{w})\s+sets?\s+of\s+(\d+)', t)
    if m:
        out['sets'], out['reps'] = WORD_NUMBERS.get(m[1]) or int(m[1]), int(m[2])
    else:
        m = re.search(rf'\b(\d+|{w})\s+sets?\b', t)
        if m:
            out['sets'] = WORD_NUMBERS.get(m[1]) or int(m[1])
        m = re.search(r'\b(\d+)\s*(?:reps?|wraps)\b', t) or re.search(r'\breps? to (\d+)\b', t)
        if m:
            out['reps'] = int(m[1])
    m = (re.search(rf'(?:@|\bat\b|\bwith\b|\bto\b)\s*({NUM}(?:\s*(?:lbs?|pounds?)?\s*(?:,|/|and)\s*{NUM})*)'
                   rf'(?![\d.])(?!\s*(?:x\b|x\d|reps?|sets?|wraps|min|sec|seconds|minutes|times))', t)
         or re.search(rf'({NUM})\s*(?:lbs?|pounds?|kg)\b', t))
    if m:
        out['lbs'] = [float(x) for x in re.findall(NUM, m[1])]
    if out.get('sets', 1) > 12 or out.get('reps', 1) > 100:
        return {}
    return out


def _build_sets(base, sc, done=False):
    n = sc.get('sets') or len(base) or 3
    lbs = sc.get('lbs') or []
    out = []
    for i in range(n):
        s = dict(base[i] if i < len(base) else (base[-1] if base else {'lbs': '', 'reps': 10}))
        s.pop('done', None)
        if sc.get('reps'):
            s['reps'] = sc['reps']
        if lbs:
            s['lbs'] = _n(lbs[i] if i < len(lbs) else lbs[-1])
        if done:
            s['done'] = True
        out.append(s)
    return out


def _desc(sets):
    reps = {s.get('reps') for s in sets}
    lbs = [s.get('lbs') for s in sets]
    r = reps.pop() if len(reps) == 1 else None
    d = f"{len(sets)}×{r}" if r not in (None, '') else f"{len(sets)} set{'s' if len(sets) > 1 else ''}"
    if any(x not in ('', None) for x in lbs):
        d += f" @ {lbs[0]}" if len(set(lbs)) == 1 else ' @ ' + ', '.join(str(x) for x in lbs)
    return d


def set_scheme(w, ex, sc):
    if not sc:
        return None
    sets = _build_sets(_sets(ex), sc)
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': sets}}], 'say': f"{ex['name']}: {_desc(sets)}?"}


def log(w, ex, sc):
    if not sc:
        return None
    base = _sets(ex)
    done = _build_sets(base, {**sc, 'sets': sc.get('sets') or 1}, done=True)
    sets = done + [dict(s) for s in base[len(done):]]
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'sets': sets}}],
            'say': f"Log {ex['name']} {_desc(done)}?"}


BETWEEN = re.compile(r"\b(?:in )?between\s+(?:the\s+)?(?P<a>[a-z][\w’'\- ]+?)\s+and\s+(?:the\s+)?"
                     r"(?P<b>[a-z][\w’'\- ]+?)(?=\s*(?:[,.;!?]|$|\b(?:please|with|for|at)\b))", re.I)


def _already(name, exercises):
    """Is a new exercise's name one the workout has? Stricter than match(): "lateral raises" is not "Seated calf
    raise", but "rack slide presses" is "Rack slide press", and "curls" could be any curl."""
    n = _norm(name)
    return any(n == _norm(e['name']) or set(n.split()) <= set(_norm(e['name']).split())
               or difflib.SequenceMatcher(None, n, _norm(e['name'])).ratio() >= 0.85 for e in exercises)


def add(w, text):
    m = ADD_NAME.search(text)
    if not m:
        return None
    name = m['n'].strip()
    if not name or _already(name, w['exercises']) or not _plausible(name):
        return None
    sc = scheme_of(text)
    exercises = w['exercises']
    at = len(exercises)
    between = BETWEEN.search(text)
    where = re.search(rf"\b(after|before)\s+(?:the\s+)?(?P<o>[a-z][\w’'\- ]+?){STOP.replace('between|', '')}", text, re.I)
    if between:
        a, b = match(between['a'], exercises), match(between['b'], exercises)
        if not (a or b):
            return None
        at = _index(b, exercises) if b else _index(a, exercises) + 1
    elif where:
        other = match(where['o'], exercises)
        if not other:
            return None
        at = _index(other, exercises) + (0 if where[1].lower() == 'before' else 1)
    elif re.search(r'\b(at the start|first|to the start|warm ?up)\b', text, re.I):
        at = 0
    name = name[0].upper() + name[1:]
    sets = _build_sets([], {'sets': 3, **sc})
    return {'ops': [{'op': 'add', 'at': at, 'exercise': {'name': name, 'sets': sets}}],
            'say': f"Add {name} {_desc(sets)}" + (f" at number {at + 1}?" if at < len(exercises) else '?')}


def jev_classifier(key, http=None):
    """A classify(text, workout, today) → intent dict from one Jev call (TypeSafe, ~0.002¢). Jev only picks
    labels: which change, which listed exercise, which day. Numbers and new names come from the text in Python
    (from_intent), since Jev doesn't read numbers or write names (docs.typesafe.ai/model-jaggedness)."""
    import httpx
    http = http or httpx.Client(timeout=10)

    def classify(text, workout, today):
        names = {}
        for e in workout.get('exercises') or []:
            names.setdefault(e['name'], e)   # option keys must be unique
        listed = list(names)
        days = {d.capitalize(): d for d in DAYS}
        questions = {
            'intent': {'type': 'choice', 'instructions': 'What does the lifter want done?', 'criteria': INTENT_CRITERIA},
            'exercise': {'type': 'choice', 'instructions': 'Which listed exercise is the message about? Names may be '
                         'misspelled or garbled by dictation.', 'criteria': {n: None for n in listed}},
            'other': {'type': 'choice', 'instructions': 'If the exercise moves next to another listed exercise, '
                      'which one?', 'criteria': {n: None for n in listed}},
            'day': {'type': 'choice', 'instructions': f'If the workout moves to another day, which day? '
                    f'Today is {today:%A}.', 'criteria': {'Today': None, 'Tomorrow': None, **{d: None for d in days}}},
        }
        if not listed:   # no workout on screen: only a lookup can come of it
            questions = {k: q for k, q in questions.items() if k not in ('exercise', 'other')}
        state = {'message': text, 'workout': [f"{i + 1}. {n}" for i, n in enumerate(listed)]}
        r = http.post(JEV_URL, headers={'Authorization': f'Bearer {key}'},
                      json={'model': JEV, 'state': state, 'questions': questions})
        r.raise_for_status()
        body = r.json()
        a = body['answers']
        sure = lambda q: a[q]['choice'] if q in a and a[q]['confidence'] >= SURE else ''
        out = {'intent': sure('intent') or 'none', 'exercise': sure('exercise'), 'other': '', 'number': 0, 'day': '',
               '_jev': {k: {x: v for x, v in ans.items() if x != 'probabilities'} for k, ans in a.items()},
               '_usage': body.get('usage', {})}
        out['_raw'] = a   # every option's probability: candidates() builds the runner-up chips from it
        return _fill(out, a, text, workout, today)
    return classify


NEXT_TO = re.compile(rf"\b(after|before|in front of|behind)\s+(?:the\s+|my\s+)?(?P<o>[a-z][\w’'\- ]+?)"
                     rf"(?=\s*(?:[,.;!?]|$|\b(?:please|and|but|then|with|for)\b))", re.I)


def _fill(out, a, text, workout, today):
    """Jev's labels for one intent → the numbers, names and day it needs, read from the text."""
    sure = lambda q: a[q]['choice'] if q in a and a[q]['confidence'] >= SURE else ''
    kind = out['intent']
    if kind == 'other':
        out['intent'] = 'none'
    if kind in ('move_after', 'move_before'):
        rel = NEXT_TO.search(text)   # the text says which one; Jev's guess is only a guess
        other = rel and match(rel['o'], workout['exercises'])
        guess = a['other']['choice']
        if rel and not other and guess and _mentioned(rel['o'], guess, every=True):   # two close: Jev's, if it fits
            other = match(guess, workout['exercises'])
        out['other'] = other['name'] if other else ''
        if other:
            out['intent'] = 'move_before' if rel[1].lower() in ('before', 'in front of') else 'move_after'
    if kind == 'replace':
        m = SWAP_TO.search(text)
        out['other'] = m['n'] if m else ''
    if kind == 'reschedule':
        said = {w for w in re.findall(r'[a-z]+', text.lower()) if w in ('today', 'tomorrow') or w in DAYS}
        if len(said) == 1:   # one day named in the text: that one, whatever Jev's guess
            d = _day(said.pop(), today)
        else:
            d = _day(a['day']['choice'], today) if sure('day') and a['day']['choice'].lower()[:3] in text.lower() else None
        out['day'] = d.isoformat() if d else ''
    nums = [float(x) for x in NUMBER.findall(text)]
    words = [WORD_NUMBERS[w] for w in re.findall(r'[a-z]+', text.lower()) if w in WORD_NUMBERS]
    if kind == 'weight':
        out['number'] = nums[-1] if len(nums) == 1 else 0
    elif kind in ('add_sets', 'drop_sets'):
        total = re.search(r'\b(?:only|just)\s+(\d+|one|two|three|four|five)\s+sets?\b', text, re.I)
        if total and out['exercise']:   # "only 2 sets of X": a total, not how many to drop
            n = WORD_NUMBERS.get(total.group(1).lower()) or int(total.group(1))
            have = next((len(_sets(e)) for e in workout['exercises'] if e['name'] == out['exercise']), 0)
            if n == have or n < 1:
                return {**out, 'intent': 'none'}
            out['intent'], out['number'] = ('add_sets', n - have) if n > have else ('drop_sets', have - n)
        else:
            out['number'] = (nums or words or [1])[0]
    elif kind == 'move_to':
        pos = re.search(r'\b(first|second|third|fourth|fifth|last|end)\b', text, re.I)
        order = ['first', 'second', 'third', 'fourth', 'fifth']
        if pos:
            p = pos.group(1).lower()
            out['number'] = len(workout['exercises']) if p in ('last', 'end') else order.index(p) + 1
    return out


GENERIC = {'barbell', 'dumbbell', 'cable', 'machine', 'seated', 'standing', 'single', 'with', 'band', 'warm',
           'warmup'}


def _words(s):
    """A name's or a message's words, plus each pair run together ("push downs" → "pushdown")."""
    w = _norm(s).split()
    return w + [a + b for a, b in zip(w, w[1:])]


def _mentioned(name, text, every=False):
    """Is the exercise named in the message (allowing typos and dictation)? Jev always picks one; this checks it.
    A word counts when it's 4+ letters and says something ("seated" alone doesn't); a name of only such words
    ("Seated row") falls back to all of its words of 3+ letters. every: all of those words, not just one ("incline
    curls" doesn't name "One arm incline raises")."""
    if not text:
        return True
    said = _words(text)
    norm = _norm(name).split()
    single = [w for w in norm if len(w) >= 4 and (every or w not in GENERIC)] or [w for w in norm if len(w) >= 3]
    heard = lambda w, r=0.75: any(w == x or (len(w) >= 4 and w[0] == x[0] and difflib.SequenceMatcher(
        None, w, x).ratio() >= r) for x in said)
    paired = {w for a, b in zip(norm, norm[1:]) if heard(a + b, 0.9) for w in (a, b)}   # "pushdown": "push downs"
    if every:
        return bool(single) and all(w in paired or heard(w) for w in single)
    return bool(paired) or any(heard(w) for w in single)


def named(text, exercises):
    """The one listed exercise the message names, read by Python: every run of 1-4 words is matched against the
    list; None unless exactly one exercise matches well. For when Jev's pick isn't in the text."""
    words = re.findall(r"[\w’'\-]+", text)
    hits = {}
    for n in (4, 3, 2, 1):
        for i in range(len(words) - n + 1):
            phrase = ' '.join(words[i:i + n])
            if len(_norm(phrase)) < 4:
                continue
            ex = match(phrase, exercises)
            if ex:
                hits.setdefault(ex['exId'], ex)
    return next(iter(hits.values())) if len(hits) == 1 else None


def from_intent(c, workout, today, text=''):
    """The classifier's answer → a proposal, checked like a rule's: names must match, numbers must fit."""
    w, kind = workout, c.get('intent')
    if kind in (None, 'none'):
        return None
    if kind == 'reschedule':
        if text and not re.search(r'\b(?:to|on|till|until)\s+(?:next\s+|this\s+)?(today|tomorrow|'
                                  + '|'.join(d[:3] for d in DAYS) + r')', text, re.I):
            return None
        if text and named(text, w['exercises']):
            return None   # "move the sword raise to tomorrow": one exercise, not the workout
        if text and re.search(r'\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d', text, re.I):
            return None   # a date in the text: Jev can't read it
        try:
            day = date.fromisoformat(c.get('day', ''))
        except ValueError:
            return None
        return reschedule(w, day) if today <= day <= today + timedelta(days=14) else None
    if kind == 'add':
        return add(w, text)
    if kind in router_read.KINDS:
        return router_read.propose(kind, w, c, text, today)
    ex = match(c.get('exercise', ''), w['exercises'])
    if not ex or not _mentioned(ex['name'], text):
        # Jev picked one the message doesn't name: Python reads it, except for a report of sets done ("log"),
        # which often names exercises that aren't in the workout
        ex = named(text, w['exercises']) if text and kind != 'log' else None
        if not ex:
            return None
    n = c.get('number') or 0
    if kind == 'remove':
        if re.search(r'\b(?:sets?|steps?|columns?|fields?)\b|\bnon-', text, re.I):
            return None   # "remove set 4 from X", "that column shouldn't be there", "the non-deadlift workout"
        return remove(w, ex)
    if kind == 'replace':
        out = replace(w, ex, c.get('other', ''))
        sc = scheme_of(text)
        if out and sc:
            out['ops'][0]['exercise']['sets'] = _build_sets(out['ops'][0]['exercise']['sets'], sc)
        return out
    if kind == 'weight':
        if re.search(r'\bkeep\b', text, re.I):
            return None   # "keep X at 25": as it is
        if n > 0:
            return weight(w, ex, n)
        sc = scheme_of(text)
        return set_scheme(w, ex, {'lbs': sc['lbs']}) if sc.get('lbs') else None
    if kind == 'scheme':
        if re.search(r'\badd\b', text, re.I):
            return None   # "change add seated back to 3x10": a new exercise, not this one's sets
        return set_scheme(w, ex, scheme_of(text))
    if kind == 'log':
        # a report names what was done; it's often not in the workout ("one set of incline curls" isn't "One arm
        # incline raises"), or several things at once: only a short report that names all of the exercise
        if text and (len(text) > 120 or not _mentioned(ex['name'], text, every=True)
                     or re.search(r'super ?set|followed|\bthen\b', text, re.I)):
            return None
        return log(w, ex, scheme_of(text))
    if kind in ('add_sets', 'drop_sets'):
        of = re.search(rf"\bsets?\s+of\s+(?:the\s+)?(?P<n>[a-z][\w’'\- ]+?){STOP}", text, re.I)
        if of and not _mentioned(ex['name'], of['n']):   # "add 3 sets of sword raises before rows": a new one
            return add(w, text) if kind == 'add_sets' else None
        n = int(n) if float(n).is_integer() and n >= 1 else 1
        return (add_sets if kind == 'add_sets' else drop_sets)(w, ex, n)
    if kind in ('move_after', 'move_before'):
        other = match(c.get('other', ''), w['exercises'])
        return move_next_to(w, ex, other, kind == 'move_after') if other else None
    if kind == 'move_to' and n and float(n).is_integer() and n >= 1:
        return move(w, ex, int(n) - 1, f'to number {int(n)}')
    return None


# ---- shapes Jev has no label for, read by Python ----

SWAP_PAIR = re.compile(
    rf"(?:(?:let'?s|can you|please|ok|okay)\s+)*(?:drop|remove|lose|ditch|cut|skip|get rid of|take)\s+(?:the\s+)?"
    rf"(?P<ex>[\w’'\- ]+?)(?:\s+out)?,?\s+(?:and|but)\s+(?:just\s+|instead\s+)?(?:do|put in|put|use|go with)\s+"
    rf"(?:the\s+|some\s+|an?\s+)?(?P<new>[a-z][\w’'\- ]+?){STOP}", re.I)


def swap_pair(text, w):
    """"drop punch laterals and just do incline raises": one swapped for another, in its place."""
    m = SWAP_PAIR.match(text)
    ex = m and len(text) <= 150 and match(m['ex'], w['exercises'])
    new = m and re.sub(r'\s+(?:in|instead)$', '', m['new'].strip(), flags=re.I)
    if not ex or not new or _already(new, w['exercises']):
        return None
    out = replace(w, ex, new)
    if out:
        sc = scheme_of(text[m.end('new'):])
        if sc:
            out['ops'][0]['exercise']['sets'] = _build_sets(out['ops'][0]['exercise']['sets'], sc)
    return {**out, 'rule': 'swap_pair'} if out else None


CUSTOM = re.compile(r"custom (?:field|column)s?\s*(?:for |called |named |of )?[“\"'‘]?(?P<n>[a-z][\w ]{0,20}?)[”\"'’]?"
                    r"(?=\s*(?:$|[.,!?]|\b(?:to|for|on|in|and)\b))", re.I)


def custom_field(text, w, last=None):
    """"add a custom field “arm” to one arm seated row": a column to log per set (#196). The exercise is the one
    named, or the one the message changed just before ("change bench to 135 and add a custom field for grip")."""
    m = CUSTOM.search(text)
    if not m or not re.search(r'\b(add|put|make|create|new)\b', text, re.I):
        return None
    rest = text[:m.start()] + ' ' + text[m.end():]
    ex = named(rest, w['exercises']) or next((e for e in w['exercises'] if e['exId'] == last), None)
    name = m['n'].strip()
    if not ex or not name or len(name.split()) > 3:
        return None
    name = name[0].upper() + name[1:]
    return {'ops': [{'op': 'set', 'exId': ex['exId'], 'fields': {'custom_name': name}}],
            'say': f"Add a “{name}” field to {ex['name']}?", 'rule': 'custom_field'}


# ---- several changes in one message: split, route each part on the workout as the parts before left it ----

SENTENCES = re.compile(r'(?:[.;!?]+\s+|\n+)')
SPLIT = re.compile(r'\s*(?:,?\s+\b(?:and then|and also|then|also|and|plus)\b\s+|,\s+(?=[a-z]))\s*', re.I)
VERB = re.compile(r'\b(drop|remove|delete|skip|lose|cut|ditch|get rid of|add|move|put|swap|change|replace|switch|'
                  r'set|take|sub)\b', re.I)
REPORT = re.compile(r"(?:so |and |but |then |actually,? |ok,? )*(?:i|we)(?:’m|'m| am| just| also| then)?\s+"
                    r"(?:did|do|was|were|used|replaced|switched|swapped|added|removed|dropped|finished|tried|got|had)\b",
                    re.I)
FILLER = re.compile(r'(?:please|pls|thanks|thank you|ok|okay|cool|great|ty)[.!]*', re.I)


def _asks(p):
    """The verb a part asks for a change with ("drop", "add" ...), or None: no verb, or a report ("I just did ...
    to switch those up")."""
    return None if REPORT.match(p) else VERB.search(p)


def parts_of(t):
    """A message → its parts, one change each: sentences, then "and" / "then" / commas inside one. A part with no
    verb of its own takes the last verb of its sentence: "can you drop meadows rows and cable rows" →
    ["can you drop meadows rows", "drop cable rows"]. "please" and "thanks" alone aren't parts."""
    out = []
    for sentence in SENTENCES.split(t):
        verb = None
        for p in (p.strip(' ,') for p in SPLIT.split(sentence)):
            if not p or FILLER.fullmatch(p):
                continue
            v = _asks(p)
            if v:
                verb = v[1].lower()
            elif verb and not re.match(r'(?:i|it|its|it’s|that|this|we|you|ok|okay|yes|ya|no|make|so|but|do|for)\b',
                                       p, re.I):
                p = f'{verb} {p}'
            else:
                verb = None   # talk in between: the next part doesn't take the verb from before it
            out.append(p)
    return out


def _apply(w, ops):
    ex, w = [dict(e) for e in w['exercises']], dict(w)
    for i, op in enumerate(ops):
        at = next((j for j, e in enumerate(ex) if e['exId'] == op.get('exId')), None)
        if op['op'] == 'remove':
            ex.pop(at)
        elif op['op'] == 'move':
            ex.insert(op['to'], ex.pop(at))
        elif op['op'] == 'add':
            ex.insert(op.get('at', len(ex)), {'exId': f'new{i}', **op['exercise']})
        elif op['op'] == 'replace':
            ex[at] = {'exId': op['exId'], **op['exercise']}
        elif op['op'] == 'set':
            ex[at] = {**ex[at], **op['fields']}
        elif op['op'] == 'workout':
            w['assignedFor'] = op['assignedFor']
    w['exercises'] = ex
    return w


def _one(text, workout, today, classify, last=None):
    out = rules(text, workout, today) or swap_pair(text, workout) or custom_field(text, workout, last)
    if out or classify is None:
        return out
    c = classify(text, workout, today)
    one = from_intent(c, workout, today, text)
    return {**one, 'rule': 'classifier:' + c['intent'], 'meta': c} if one else None


BACK_OFF = re.compile(r"\b(keep|never ?mind|nvm|cancel|scratch that|wait|instead|rather|unless|maybe|or (?:keep|put|"
                      r"move|leave|just|do))\b", re.I)


def _several(parts, workout, today, classify, text=None):
    """Each part with a verb routed on the workout as the parts before left it; all must work. Parts with no verb
    ("ok", "they are shit", "legs aren't ready yet") are talk and skipped, unless one backs off a change made
    before it ("drop X. Or keep it")."""
    ops, says, metas, cur, done, last = [], [], [], workout, False, None
    for p in parts:
        if not _asks(p):
            if done and BACK_OFF.search(p):
                return None
            continue
        done = True
        one = _one(p, cur, today, classify, last)
        if (not one or one.get('read') or not one['ops']
                or any(str(o.get('exId', '')).startswith('new') for o in one['ops'])):
            return None
        ops += one['ops']
        says.append(one['say'].rstrip('?'))
        metas.append(one.get('meta'))
        cur = _apply(cur, one['ops'])
        last = one['ops'][-1].get('exId') or last
    if not ops:
        return None
    if len(says) == 1:   # one change and some talk: the whole message may say more about it ("Add: X. 3x10 @ 40")
        whole = _one(text or ' '.join(parts), workout, today, classify)
        if whole and whole['ops'] and not whole.get('read'):
            return whole
        return {'ops': ops, 'say': says[0] + '?', 'rule': 'part:' + one['rule'], 'meta': metas[0]}
    return {'ops': ops, 'say': '; '.join(says) + '?', 'rule': 'several', 'meta': {'parts': metas}}


def route(text, workout, today, classify=None):
    """One message → a proposal, or None for Claude. Rules first (free), then the classifier if given; a message
    with several changes is split and every part must work."""
    if not text or not text.strip():
        return None
    t = ' '.join(text.split())
    if not workout or not workout.get('exercises'):   # no workout on screen: a lookup or Claude
        if classify is None or len(t) > 300:
            return None
        bare = {**(workout or {}), 'exercises': []}
        try:
            c = classify(t, bare, today)
            one = from_intent(c, bare, today, t)
        except Exception:
            return None
        return {**one, 'rule': 'classifier:' + c['intent'], 'meta': c} if one and one.get('read') else None
    out = rules(t, workout, today)
    if out or len(t) > 300:
        return out
    try:
        parts = parts_of(t)
        if 1 < len(parts) <= 5:
            out = _several(parts, workout, today, classify, t)
            if out:
                return out
            if sum(bool(_asks(p)) for x in SENTENCES.split(t) for p in SPLIT.split(x) if p) > 1:
                return None   # several changes and one didn't work: a guess at the whole would be one of them
        out = _one(t, workout, today, classify)
        pieces = [p for x in SENTENCES.split(t) for p in SPLIT.split(x) if p]
        if out and not out['rule'].endswith('log') and any(REPORT.match(p) for p in pieces) \
                and not any(_asks(p) for p in pieces):
            return None   # "I removed a set of chest flies": what they did, not what to do
        return out
    except Exception:   # the router must never block a message
        return None


# ---- top guesses: up to k chips, the user picks one or asks Wilo ----

def _probs(ans):
    p = ans.get('probabilities')
    if isinstance(p, dict) and p:
        return p
    if isinstance(p, list) and p:
        return {x.get('choice') or x.get('label'): x.get('probability', x.get('p', 0)) for x in p}
    return {ans['choice']: ans['confidence']}


def candidates(c, workout, today, text, k=3):
    """Up to k proposals from one Jev answer, likeliest first: Jev's top intents × top exercises, each checked."""
    a = c.get('_raw')
    if not a:
        one = from_intent(c, workout, today, text)
        return [{**one, 'rule': 'classifier:' + c['intent']}] if one else []
    pi, pe = _probs(a['intent']), _probs(a['exercise'])
    combos = []
    for kind, p1 in sorted(pi.items(), key=lambda kv: -kv[1])[:5]:
        if kind == 'other':
            continue
        exs = [('', 1.0)] if kind in ('reschedule', 'add', *router_read.KINDS) else sorted(pe.items(), key=lambda kv: -kv[1])[:3]
        combos += [(p1 * p2, kind, ex) for ex, p2 in exs]
    out, seen = [], set()
    for score, kind, ex in sorted(combos, key=lambda t: -t[0]):
        cc = _fill({'intent': kind, 'exercise': ex, 'other': '', 'number': 0, 'day': ''}, a, text, workout, today)
        prop = from_intent(cc, workout, today, text)
        if not prop:
            continue
        key = json.dumps(prop['ops'] or prop.get('read'), sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append({**prop, 'rule': 'classifier:' + cc['intent'], 'score': round(score, 3)})
        if len(out) == k:
            break
    return out


def route_top(text, workout, today, classify, k=3):
    """Up to k chips for one message (the user taps one, or "Ask Wilo"); [] sends it straight to Claude."""
    if not workout or not workout.get('exercises') or not text or not text.strip():
        return []
    t = ' '.join(text.split())
    out = rules(t, workout, today)
    if out:
        return [out]
    if len(t) > 300:
        return []
    try:
        parts = parts_of(t)
        if 1 < len(parts) <= 5:
            out = _several(parts, workout, today, classify)
            if out:
                return [out]
        return candidates(classify(t, workout, today), workout, today, t, k)
    except Exception:   # the router must never block a message
        return []


# ---- a referee for unsure chips: Haiku picks one, or none (the message goes to Claude) ----

REFEREE_PROMPT = """A lifter typed or dictated this message mid-workout. A cheap router guessed which edit they want
and made these chips. Pick the chip that does exactly what the message asks, or 0 if none does (a question, a
report, chat, advice, several edits, or every chip is off). Don't pick a chip that only roughly fits."""
REFEREE_SCHEMA = {'type': 'object', 'properties': {'chip': {'type': 'integer'}}, 'required': ['chip'],
                  'additionalProperties': False}


def haiku_referee(client):
    """referee(text, workout, chips) → the chip Haiku picks, or None (~0.01¢ a call)."""
    def referee(text, workout, chips, usage=None):
        listed = '\n'.join(f"{i + 1}. {e['name']}" for i, e in enumerate(workout['exercises']))
        options = '\n'.join(f"{i + 1}. {c['say']}" for i, c in enumerate(chips))
        r = client.messages.create(
            model=HAIKU, max_tokens=256, system=REFEREE_PROMPT,
            output_config={'effort': 'low', 'format': {'type': 'json_schema', 'schema': REFEREE_SCHEMA}},
            messages=[{'role': 'user', 'content': f"Workout:\n{listed}\n\nMessage: {text}\n\nChips:\n{options}"}])
        n = json.loads(next(b.text for b in r.content if b.type == 'text'))['chip']
        if usage is not None:
            usage.append(r.usage)
        return chips[n - 1] if 1 <= n <= len(chips) else None
    return referee


def route_refereed(text, workout, today, classify, referee, k=3, sure=0.8):
    """One chip: Jev's first when it's sure (score ≥ sure) and alone, else Haiku picks among the top k."""
    chips = route_top(text, workout, today, classify, k)
    if not chips:
        return None
    if len(chips) == 1 and chips[0].get('score', 1) >= sure:
        return chips[0]
    try:
        pick = referee(' '.join(text.split()), workout, chips)
    except Exception:
        return None
    return {**pick, 'rule': pick['rule'] + '+haiku'} if pick else None
