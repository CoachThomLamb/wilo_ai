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


def replace(w, ex, new_name):
    new_name = new_name.strip().rstrip('.!')
    if (not new_name or match(new_name, [ex]) or len(new_name) > 60
            or re.search(r'\d|\b(reps?|sets?|lbs?|pounds|seconds|each|side)\b', new_name, re.I)):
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
POLITE = r'(?:\s*(?:please|pls|for me|today|instead))*[.!]*'
RULES = [
    ('remove', rf'(?:let\'?s |can you |please )?(?:drop|remove|delete|skip|lose|cut|ditch|nix|scrap) {EX}{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: remove(w, ex))),
    ('remove', rf'(?:let\'?s |can you |please )?take {EX} out{POLITE}',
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
    ('move', rf'(?:move|put|do) {EX} (?:to )?(?:the )?(?P<pos>first|second|third|fourth|1st|2nd|3rd|4th|last|end|next)(?: one)?{POLITE}',
     lambda w, m, t: _with(m, w, lambda ex: _position(w, ex, m['pos']))),
    ('reschedule', rf'(?:move|push|switch|change|bump) (?:this|it|the workout|this workout|today\'?s workout|today|the session)(?: workout)? to (?P<day>today|tomorrow|(?:next |this )?\w+day|\d{{4}}-\d{{2}}-\d{{2}}){POLITE}',
     lambda w, m, t: reschedule(w, _day(m['day'], t))),
]
RULES = [(name, re.compile(rx, re.I), build) for name, rx, build in RULES]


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
SURE = 0.6   # below this a Jev answer goes to Claude
INTENT_CRITERIA = {
    'remove': 'Take one exercise out of the workout',
    'replace': 'Swap one exercise for a different exercise',
    'weight': 'Set the weight of one exercise',
    'add_sets': 'Add sets to one exercise',
    'drop_sets': 'Take sets off one exercise',
    'move_after': 'Move one exercise to right after another exercise',
    'move_before': 'Move one exercise to right before another exercise',
    'move_to': 'Move one exercise to a numbered position (first, second, last ...)',
    'reschedule': 'Move the whole workout to another day',
}
SWAP_TO = re.compile(r'\b(?:to|for|with|into)\s+(?:an?\s+|the\s+|some\s+)?([a-z][\w’\'\- ]{2,40}?)\s*[.!]*$', re.I)
NUMBER = re.compile(r'(\d+(?:\.\d+)?)')
WORD_NUMBERS = {'one': 1, 'a': 1, 'another': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5}


def jev_classifier(key, http=None):
    """A classify(text, workout, today) → intent dict from one Jev call (TypeSafe, ~0.002¢). Jev only picks
    labels: which change, which listed exercise, which day or position. Numbers and a swap's new name come from
    the text in Python, since Jev doesn't read numbers or write names (docs.typesafe.ai/model-jaggedness)."""
    import httpx
    http = http or httpx.Client(timeout=5)

    def classify(text, workout, today):
        names = {}
        for e in workout['exercises']:
            names.setdefault(e['name'], e)   # option keys must be unique
        listed = list(names)
        days = {d.capitalize(): d for d in DAYS}
        questions = {
            'one_change': {'type': 'noul', 'instructions': 'Does the message ask for exactly one edit to the '
                           'workout, clearly enough to make without asking anything back?',
                           'criteria': {'true': 'One clear edit: remove, swap, set a weight, add or drop sets, move '
                                                'an exercise, or move the workout to another day',
                                        'false': 'A question, a report of what was done, a yes/no reply, two or '
                                                 'more edits, or anything else'}},
            'intent': {'type': 'choice', 'instructions': 'Which edit does the message ask for?',
                       'criteria': INTENT_CRITERIA},
            'exercise': {'type': 'choice', 'instructions': 'Which listed exercise is the edit about? Names may be '
                         'misspelled or garbled by dictation.', 'criteria': {n: None for n in listed}},
            'other': {'type': 'choice', 'instructions': 'If the exercise moves next to another listed exercise, '
                      'which one?', 'criteria': {n: None for n in listed}},
            'day': {'type': 'choice', 'instructions': f'If the workout moves to another day, which day? '
                    f'Today is {today:%A}.', 'criteria': {'Today': None, 'Tomorrow': None, **{d: None for d in days}}},
        }
        state = {'message': text, 'workout': [f"{i + 1}. {n}" for i, n in enumerate(listed)]}
        r = http.post(JEV_URL, headers={'Authorization': f'Bearer {key}'},
                      json={'model': JEV, 'state': state, 'questions': questions})
        r.raise_for_status()
        body = r.json()
        a = body['answers']
        out = {'intent': 'none', 'exercise': '', 'other': '', 'number': 0, 'day': '',
               '_jev': {k: {x: v for x, v in ans.items() if x != 'probabilities'} for k, ans in a.items()},
               '_usage': body.get('usage', {})}
        intent = a['intent']
        if a['one_change']['noul'] < SURE or intent['confidence'] < SURE:
            return out
        out['intent'] = intent['choice']
        if intent['choice'] != 'reschedule':
            if a['exercise']['confidence'] < SURE:
                return {**out, 'intent': 'none'}
            out['exercise'] = a['exercise']['choice']
        if intent['choice'] in ('move_after', 'move_before'):
            out['other'] = a['other']['choice'] if a['other']['confidence'] >= SURE else ''
        if intent['choice'] == 'replace':
            m = SWAP_TO.search(text)
            out['other'] = m.group(1) if m else ''
        if intent['choice'] == 'reschedule' and a['day']['confidence'] >= SURE:
            d = _day(a['day']['choice'], today)
            out['day'] = d.isoformat() if d else ''
        nums = [float(x) for x in NUMBER.findall(text)]
        words = [WORD_NUMBERS[w] for w in re.findall(r'[a-z]+', text.lower()) if w in WORD_NUMBERS]
        if intent['choice'] == 'weight':
            out['number'] = nums[-1] if len(nums) == 1 else 0   # two numbers: which one? the coach
        elif intent['choice'] in ('add_sets', 'drop_sets'):
            total = re.search(r'\b(?:only|just)\s+(\d+|one|two|three|four|five)\s+sets?\b', text, re.I)
            if total:   # "only 2 sets of X": a total, not how many to drop
                n = WORD_NUMBERS.get(total.group(1).lower()) or int(total.group(1))
                have = next((len(_sets(e)) for e in workout['exercises'] if e['name'] == out['exercise']), 0)
                if n == have or n < 1:
                    return {**out, 'intent': 'none'}
                out['intent'], out['number'] = ('add_sets', n - have) if n > have else ('drop_sets', have - n)
            else:
                out['number'] = (nums or words or [1])[0]
        elif intent['choice'] == 'move_to':
            pos = re.search(r'\b(first|second|third|fourth|fifth|last|end)\b', text, re.I)
            order = ['first', 'second', 'third', 'fourth', 'fifth']
            if pos:
                p = pos.group(1).lower()
                out['number'] = len(workout['exercises']) if p in ('last', 'end') else order.index(p) + 1
        return out
    return classify


def from_intent(c, workout, today):
    """The classifier's answer → a proposal, checked like a rule's: names must match, numbers must fit."""
    w, kind = workout, c.get('intent')
    if kind in (None, 'none'):
        return None
    if kind == 'reschedule':
        try:
            day = date.fromisoformat(c.get('day', ''))
        except ValueError:
            return None
        return reschedule(w, day) if today <= day <= today + timedelta(days=14) else None
    ex = match(c.get('exercise', ''), w['exercises'])
    if not ex:
        return None
    n = c.get('number') or 0
    if kind == 'remove':
        return remove(w, ex)
    if kind == 'replace':
        return replace(w, ex, c.get('other', ''))
    if kind == 'weight':
        return weight(w, ex, n) if n > 0 else None
    if kind in ('add_sets', 'drop_sets'):
        n = int(n) if float(n).is_integer() and n >= 1 else 1
        return (add_sets if kind == 'add_sets' else drop_sets)(w, ex, n)
    if kind in ('move_after', 'move_before'):
        other = match(c.get('other', ''), w['exercises'])
        return move_next_to(w, ex, other, kind == 'move_after') if other else None
    if kind == 'move_to' and n and float(n).is_integer() and n >= 1:
        return move(w, ex, int(n) - 1, f'to number {int(n)}')
    return None


def route(text, workout, today, classify=None):
    """One message → a proposal, or None for Claude. Rules first (free), then the classifier if given."""
    if not workout or not workout.get('exercises') or not text or not text.strip():
        return None
    out = rules(text, workout, today)
    if out or classify is None:
        return out
    t = ' '.join(text.split())
    if len(t) > 200:
        return None
    try:
        c = classify(t, workout, today)
    except Exception:   # the router must never block a message
        return None
    out = from_intent(c, workout, today)
    return {**out, 'rule': 'classifier:' + c['intent'], 'meta': c} if out else None
