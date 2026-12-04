"""
Read and write workouts in users/{uid}/workouts (#126), todos in users/{uid}/todos (#64), days in
users/{uid}/days (#156), events in users/{uid}/events (#168) and the coaching profile in
users/{uid}/coach/profile (#48). Only workouts have CLI commands so far.

A workout is one doc from plan to done: the plan as first written, the coach's diffs to it, the
plan as it is now (`exercises` = apply_diffs(plan, diffs), written here with each diff), and the
user's log, which only the tracker writes. The coach never touches the log; the tracker never
touches the plan.

What the coach reads is a view, not the whole doc (#143: every tool result is resent on each later
call of a chat): no original plan or diffs, no bookkeeping, no empty fields, at most MAX_LIST.

Settings come from config/wilo.json, and the workout shape from
schema/workout.schema.json. Output is JSON on stdout.

    .venv/bin/python -m wilo.data recent [--status planned|"in progress"|done] [--limit N]
    .venv/bin/python -m wilo.data get <docId>
    .venv/bin/python -m wilo.data assign <file.json|-> [--write]
    .venv/bin/python -m wilo.data change <docId> <ops.json|-> [--write]
    .venv/bin/python -m wilo.data history <exercise name> [--limit N]
    .venv/bin/python -m wilo.data names
    .venv/bin/python -m wilo.data records [--all] [--write]
    .venv/bin/python -m wilo.data pg-backfill [--write] [--force]

assign and change are dry runs unless --write is passed. GOOGLE_APPLICATION_CREDENTIALS,
if set, overrides the key path in the config.

The database is picked by WILO_DB (#241): firestore (default), postgres (DATABASE_URL, wilo/pg.py) or dual
(reads from Firestore, writes to both). pg-backfill copies Firestore into Postgres whatever WILO_DB is.
"""

import argparse
import copy
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / 'config' / 'wilo.json').read_text())
SCHEMA = json.loads((ROOT / 'schema' / 'workout.schema.json').read_text())
WORKOUTS = 'workouts'
STATUSES = ('planned', 'in progress', 'done')
MAX_LIST = 7  # reads for the coach are capped: every result stays in the chat (#143)


def _validator(name):
    return Draft202012Validator({**SCHEMA, '$ref': f'#/$defs/{name}'}, format_checker=Draft202012Validator.FORMAT_CHECKER)


VALIDATORS = {name: _validator(name) for name in ('workout', 'plannedWorkout', 'op')}


def validate(doc, kind='workout'):
    """Schema errors as readable strings, e.g. 'exercises/0/sets/1/reps: -5 is not valid ...'.
    kind: 'workout' (a stored doc), 'plannedWorkout' (what assign takes) or 'op' (one diff op)."""
    return [f"{'/'.join(map(str, e.absolute_path)) or '(workout)'}: {e.message}"
            for e in sorted(VALIDATORS[kind].iter_errors(doc), key=lambda e: list(map(str, e.absolute_path)))]


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def doc_id(doc, now):
    """Tracker-style ID, e.g. 06-oct-07:11-legs-."""
    slug = re.sub(r'\s+', '-', doc.get('name', 'workout')[:5].lower())
    return f"{now.astimezone().strftime('%d-%b-%H:%M').lower()}-{slug}"


BACKENDS = ('firestore', 'postgres', 'dual')


def backend():
    """WILO_DB: firestore (default), postgres, or dual (#241: reads from Firestore, writes to both)."""
    name = os.environ.get('WILO_DB', 'firestore').strip().lower() or 'firestore'
    if name not in BACKENDS:
        raise ValueError(f'WILO_DB={name!r}: use one of {", ".join(BACKENDS)}')
    return name


def firestore_client():
    """Firestore. Also starts the Firebase app, which the sign-in checks (verify_id_token) need whatever the backend."""
    import firebase_admin
    from firebase_admin import credentials, firestore
    key = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS') or os.path.expanduser(CONFIG['credentials'])
    # No key file (e.g. on Cloud Run): use the environment's own identity, so no JSON key ships in the container.
    cred = credentials.Certificate(key) if os.path.exists(key) else credentials.ApplicationDefault()
    if not firebase_admin._apps:
        firebase_admin.initialize_app(cred, {'projectId': CONFIG['project']})
    return firestore.client(database_id=CONFIG['database'])


def postgres_client():
    from wilo import pg
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise RuntimeError('DATABASE_URL is not set (the Render Postgres connection string)')
    return pg.Client(url)


def connect():
    """The database the rest of the code reads and writes, picked by WILO_DB. The functions below take it as
    `db` and only use calls both backends have (wilo/pg.py)."""
    name = backend()
    fs = firestore_client()  # always: the Firebase app is needed for sign-in even on Postgres
    if name == 'firestore':
        return fs
    from wilo import pg
    return postgres_client() if name == 'postgres' else pg.Dual(fs, postgres_client())


def collection(db, uid, name):
    return db.collection('users').document(uid).collection(name)


# ---- the plan: diffs -------------------------------------------------------

def _find(exercises, ex_id):
    for i, x in enumerate(exercises):
        if x.get('exId') == ex_id:
            return i
    raise ValueError(f'no exercise with exId {ex_id!r}')


def apply_diffs(plan, diffs):
    """The plan as it is now: every diff's ops applied in order, to a copy. The one place diffs mean anything.
    Returns (exercises, workout_fields) where workout_fields holds a 'workout' op's name/assignedFor.
    Raises ValueError on an op that doesn't fit (unknown exId, ...)."""
    exercises, fields = copy.deepcopy(plan), {}
    for d in diffs:
        for op in d['ops']:
            kind = op['op']
            if kind == 'add':
                exercises.insert(op.get('at', len(exercises)), copy.deepcopy(op['exercise']))
            elif kind == 'remove':
                exercises.pop(_find(exercises, op['exId']))
            elif kind == 'replace':
                exercises[_find(exercises, op['exId'])] = copy.deepcopy(op['exercise'])
            elif kind == 'move':
                exercises.insert(op['to'], exercises.pop(_find(exercises, op['exId'])))
            elif kind == 'set':
                exercises[_find(exercises, op['exId'])].update(copy.deepcopy(op['fields']))
            elif kind == 'workout':
                fields.update({k: op[k] for k in ('name', 'assignedFor') if k in op})
    return exercises, fields


def _with_ids(exercises, next_id):
    """Give each exercise a new server exId (x1, x2, ...). Returns (exercises, next_id)."""
    out = []
    for x in exercises:
        out.append({**x, 'exId': f'x{next_id}'})
        next_id += 1
    return out, next_id


def _planned_sets(exercises):
    """The plan's sets are what to do, never what was done."""
    return [{**x, 'sets': [{**s, 'done': False} for s in x.get('sets', [])]} for x in exercises]


def _outline(exercises):
    """What assign and change return: the exercises' ids and order, not the whole plan back (#143)."""
    return [{'exId': x['exId'], 'name': x['name'], 'sets': len(x.get('sets', []))} for x in exercises]


def assign(db, uid, workout, write, now):
    """Plan a new workout: status planned, every exercise gets an exId. Dry run unless write."""
    errors = validate(workout, 'plannedWorkout')
    if errors:
        return {'ok': False, 'errors': errors}
    plan, next_id = _with_ids(_planned_sets(workout['exercises']), 1)
    doc = {'id': f'prog_{int(now.timestamp() * 1000)}', 'name': workout['name'],
           'assignedFor': workout.get('assignedFor') or _iso(now), 'status': 'planned', 'createdAt': _iso(now),
           'plan': plan, 'diffs': [], 'exercises': plan, 'nextExId': next_id, 'log': [], 'logBase': 0}
    key = doc_id(doc, now)
    path = f'users/{uid}/{WORKOUTS}/{key}'
    errors = validate(doc)
    if errors:
        return {'ok': False, 'errors': errors}
    out = {'docId': key, 'name': doc['name'], 'assignedFor': doc['assignedFor'], 'exercises': _outline(plan)}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, **out}
    ref = collection(db, uid, WORKOUTS).document(key)
    if ref.get().exists:
        return {'ok': False, 'errors': [f'{path} already exists']}
    ref.set(doc)
    return {'ok': ref.get().to_dict() == doc, 'path': path, **out}


def change(db, uid, doc_id, ops, write, now):
    """Add one diff (a list of ops) to a workout's plan. Returns the plan's outline as it would be / now is.
    Refuses a done workout: its plan is history. Never touches the log. Dry run unless write."""
    path = f'users/{uid}/{WORKOUTS}/{doc_id}'
    ref = collection(db, uid, WORKOUTS).document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'{path} not found']}
    doc = snap.to_dict()
    if doc.get('status') == 'done':
        return {'ok': False, 'errors': [f'{path} is done; its plan is history until reopened (reopen_workout)']}
    if not ops:
        return {'ok': False, 'errors': ['no ops']}
    errors = [f'ops/{i}/{e}' for i, op in enumerate(ops) for e in validate(op, 'op')]
    if errors:
        return {'ok': False, 'errors': errors}
    next_id, stored = doc.get('nextExId', 1), []
    for op in ops:  # new exercises get their exId now, so replaying the diffs always gives the same ids
        op = copy.deepcopy(op)
        if op['op'] in ('add', 'replace'):
            (op['exercise'],), next_id = _with_ids(_planned_sets([op['exercise']]), next_id)
        if op['op'] == 'set' and 'sets' in op['fields']:
            op['fields']['sets'] = _planned_sets([{'sets': op['fields']['sets']}])[0]['sets']
        stored.append(op)
    diffs = doc.get('diffs', []) + [{'at': _iso(now), 'ops': stored}]
    try:
        exercises, fields = apply_diffs(doc.get('plan', []), diffs)
    except ValueError as e:
        return {'ok': False, 'errors': [str(e)]}
    update = {'diffs': diffs, 'exercises': exercises, 'nextExId': next_id, **fields}
    errors = validate({**doc, **update})
    if errors:
        return {'ok': False, 'errors': errors}
    out = {'exercises': _outline(exercises), **fields}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, **out}
    ref.update(update)  # only the plan's fields: the tracker's log is left as it is
    return {'ok': True, 'path': path, **out}


def reopen(db, uid, doc_id, write, now):
    """A done workout back to in progress, the same as tapping Done ✓ in the tracker (#237, #250): its log,
    finishedAt and rating stay, and change works on it again. Dry run unless write."""
    path = f'users/{uid}/{WORKOUTS}/{doc_id}'
    ref = collection(db, uid, WORKOUTS).document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'{path} not found']}
    status = snap.to_dict().get('status')
    if status != 'done':
        return {'ok': False, 'errors': [f'{path} is {status}, not done; nothing to reopen']}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, 'status': 'in progress'}
    ref.update({'status': 'in progress', 'updatedAt': _iso(now)})
    return {'ok': True, 'path': path, 'status': 'in progress'}


# ---- reading ---------------------------------------------------------------

def when(w):
    """What to sort a workout by: when it was finished, else last logged, else the date it's for."""
    return w.get('finishedAt') or w.get('updatedAt') or w.get('assignedFor') or ''


def workouts(db, uid, status=None):
    """The user's whole workout docs, newest first; only one status if given."""
    docs = [{'docId': d.id, **d.to_dict()} for d in collection(db, uid, WORKOUTS).stream()]
    return sorted([w for w in docs if not status or w.get('status') == status], key=when, reverse=True)


def slim(value, drop=('instanceId', 'fallback')):
    """No bookkeeping and no null, empty or false fields (a set without `done` wasn't done). Keeps 0 and exId."""
    if isinstance(value, dict):
        out = {k: slim(v, drop) for k, v in value.items() if k not in drop}
        return {k: v for k, v in out.items() if v is not False and v not in (None, '', [], {})}
    if isinstance(value, list):
        return [slim(v, drop) for v in value]
    return value


def view(w):
    """A workout as the coach reads it in a list: the plan as it is now (unless done) and the log (once something
    is logged), trimmed. Not the original plan, the diffs or the counters: get_workout has the whole doc."""
    out = {k: w[k] for k in ('docId', 'name', 'status', 'assignedFor', 'finishedAt', 'rating') if w.get(k)}
    out['date'] = str(w.get('assignedFor') or '')[:10]
    if w.get('status') != 'done':
        out['exercises'] = slim(w.get('exercises', []))
    if w.get('log'):
        out['log'] = slim(w['log'], ('instanceId', 'fallback', 'cue'))
    if w.get('diffs'):
        out['changes'] = len(w['diffs'])
    return out


def recent(db, uid, status, limit):
    """Workouts for the coach, at most MAX_LIST. Planned: earliest day first, so today's is first (#138: newest
    first hid today behind a week of later plans). Otherwise newest first."""
    rows = workouts(db, uid, status)
    if status == 'planned':
        rows.sort(key=lambda w: (str(w.get('assignedFor') or '')[:10], w['docId']))
    return [view(w) for w in rows[:min(limit, MAX_LIST)]]


def get(db, uid, doc_id):
    snap = collection(db, uid, WORKOUTS).document(doc_id).get()
    return {'docId': snap.id, **snap.to_dict()} if snap.exists else {'ok': False, 'errors': ['not found']}


# ---- short answers for the coach (#143) -------------------------------------
# Python picks the workout and shapes it; the coach gets one line per exercise instead of JSON (JSON repeats
# "lbs", "reps", "done" on every set, and every result is resent on each later call of a chat).
# Shaped by the real data: the log's order isn't the plan's (exercises the user adds come first), so plan and
# log are matched by exId; the log's `timed` is unreliable (#85), so the plan's wins; weights change set to set,
# so each done set is listed; blank, 0 and missing weights are left out.

def _set(s, timed):
    reps = s.get('reps')
    out = (f'{reps}s' if timed else str(reps)) if reps not in (None, '') else '?'
    if s.get('lbs') not in (None, '', 0):
        out += f'@{s["lbs"]}'
    if s.get('custom'):
        out += f' {s["custom"]}'
    return out


def _sets(sets, timed):
    """'10@90 2×10@270 9@360': each set, repeats in a row grouped."""
    parts = []
    for s in sets:
        one = _set(s, timed)
        if parts and parts[-1][1] == one:
            parts[-1][0] += 1
        else:
            parts.append([1, one])
    return ' '.join(one if n == 1 else f'{n}×{one}' for n, one in parts)


def _note(e):
    return f' (note: {e["note"].strip()})' if (e.get('note') or '').strip() else ''


def _media(e):
    """' [1 video, 2 photos]' when the user attached form videos/photos to the exercise (#152)."""
    kinds = [m.get('type') for m in e.get('media') or []]
    parts = [f'{n} {k}{"s" if n > 1 else ""}' for k in ('video', 'photo') if (n := kinds.count('image' if k == 'photo' else k))]
    return f' [{", ".join(parts)}]' if parts else ''


def _done_line(e, timed):
    done = [s for s in e.get('sets', []) if s.get('done')]
    return f'{e["name"].strip()} {_sets(done, timed)}{_note(e)}{_media(e)}' if done else None


def summary(db, uid, today, days=14):
    """Recent training as text, for planning: one line per workout done in the last `days` (newest first) with
    the sets that were done, then the workouts planned from today on."""
    days = max(1, min(int(days), 28))
    since = (datetime.fromisoformat(today) - timedelta(days=days)).date().isoformat()
    lines = []
    for w in workouts(db, uid):
        day = str(w.get('assignedFor') or w.get('finishedAt') or '')[:10]
        if w.get('status') == 'planned' or day < since:
            continue
        timed = {e.get('exId'): e.get('timed') for e in w.get('exercises', [])}
        done, skipped = [], []
        for e in w.get('log', []):
            if e.get('removed'):
                continue
            line = _done_line(e, timed.get(e.get('exId'), e.get('timed')))
            (done.append(line) if line else skipped.append(e['name'].strip()))
        status = '' if w.get('status') == 'done' else f' [{w.get("status")}]'
        rest = f' | not done: {", ".join(skipped)}' if skipped else ''
        lines.append(f'{day} {w["name"]}{status}: {" | ".join(done) or "nothing logged"}{rest}')
    if not lines:
        lines.append(f'nothing done since {since}')
    planned = sorted((w for w in workouts(db, uid, 'planned') if str(w.get('assignedFor') or '')[:10] >= today),
                     key=lambda w: str(w.get('assignedFor') or ''))
    if planned:
        lines.append('planned: ' + ', '.join(f'{str(w.get("assignedFor"))[:10]} {w["name"]} ({len(w.get("exercises", []))} exercises)'
                                              for w in planned))
    return '\n'.join(lines)


def current(db, uid, today):
    """The workout the user is on, as text: the one in progress, else today's plan. One line per exercise:
    exId, name, the plan as it is now and the sets logged so far. Exercises the user added are marked."""
    ws = workouts(db, uid)
    w = next((x for x in ws if x.get('status') == 'in progress'), None) or next(
        (x for x in ws if x.get('status') == 'planned' and str(x.get('assignedFor') or '')[:10] == today), None)
    if not w:
        nxt = min((x for x in ws if x.get('status') == 'planned' and str(x.get('assignedFor') or '')[:10] > today),
                  key=lambda x: str(x.get('assignedFor')), default=None)
        return f'nothing in progress or planned for {today}' + (
            f'; next planned: {str(nxt["assignedFor"])[:10]} {nxt["name"]} (docId {nxt["docId"]})' if nxt else '')
    log = {e.get('exId'): e for e in w.get('log', [])}
    lines = [f'{w["name"]} (docId {w["docId"]}, {str(w.get("assignedFor") or "")[:10]}, {w.get("status")})']
    for e in w.get('exercises', []):
        timed = e.get('timed')
        mine = log.pop(e.get('exId'), None)
        name = (mine or e)['name'].strip()
        line = f'{e.get("exId")} {name}: plan {_sets(e.get("sets", []), timed)}'
        if mine and mine.get('removed'):
            line += ' | removed by the user'
        elif mine:
            done = [s for s in mine.get('sets', []) if s.get('done')]
            line += f' | done {_sets(done, timed) if done else "none"}{_note(mine)}'
        lines.append(line)
    for e in log.values():   # what's left: exercises the user added in the tracker
        if not e.get('removed'):
            done = [s for s in e.get('sets', []) if s.get('done')]
            lines.append(f'{e.get("exId")} {e["name"].strip()} (added by the user): done '
                         f'{_sets(done, e.get("timed")) if done else "none"}{_note(e)}')
    return '\n'.join(lines)


def _logged(db, uid):
    """Workouts with something logged (in progress or done), newest first, with the exercises the user kept."""
    out = []
    for w in workouts(db, uid):
        kept = [x for x in w.get('log', []) if not x.get('removed')]
        if kept:
            out.append({**w, 'log': kept})
    return out


def _plain(word):
    return word[:-1] if len(word) > 3 and word.endswith('s') and not word.endswith('ss') else word


def name_matches(query, name):
    """Loose match for cosmetic differences only: case, spacing, punctuation, plurals, word order.
    Synonyms ("crane-plane" vs "Basic cranes") are left to the LLM, using `names`."""
    words = lambda s: {_plain(w) for w in re.findall(r'[a-z0-9]+', s.lower())}
    squash = lambda s: _plain(re.sub(r'[^a-z0-9]', '', s.lower()))
    return words(query) <= words(name) or squash(query) in squash(name)



def history(db, uid, query, limit):
    """Logged sets for exercises whose name matches, newest first."""
    out = []
    for w in _logged(db, uid):
        for e in w['log']:
            if name_matches(query, e['name']):
                out.append({'finishedAt': w.get('finishedAt'), 'status': w.get('status'), 'workout': w['name'],
                            'docId': w['docId'], 'name': e['name'], 'custom_name': e.get('custom_name'), 'sets': e['sets']})
    return out[:limit]


def names(db, uid):
    """Every distinct exercise name the user has logged, with how often and when it was last done."""
    seen = {}
    for w in _logged(db, uid):
        for e in w['log']:
            n = seen.setdefault(e['name'], {'name': e['name'], 'count': 0, 'lastDone': when(w)})
            n['count'] += 1
    return sorted(seen.values(), key=lambda n: n['name'].strip().lower())


def diff(old, new, path=''):
    """Changes between two docs as 'path: old -> new' strings."""
    if isinstance(old, dict) and isinstance(new, dict):
        return [c for k in sorted(set(old) | set(new), key=str)
                for c in diff(old.get(k, '<missing>'), new.get(k, '<missing>'), f'{path}/{k}' if path else str(k))]
    if isinstance(old, list) and isinstance(new, list):
        n = max(len(old), len(new))
        pad = lambda xs: xs + ['<missing>'] * (n - len(xs))
        return [c for i, (a, b) in enumerate(zip(pad(old), pad(new))) for c in diff(a, b, f'{path}/{i}')]
    return [] if old == new else [f'{path}: {json.dumps(old, default=str)} -> {json.dumps(new, default=str)}']



TODO_FIELDS = ('text', 'done', 'due', 'notes')  # loose on purpose: free text, due like '2026-10-12' or '2026-10-12 19:00'


def todos(db, uid, include_done=False):
    """Todos, open first: dated ones by due (earliest first), then undated by when they were added."""
    docs = [{'docId': d.id, **d.to_dict()} for d in collection(db, uid, 'todos').stream()]
    docs = [t for t in docs if include_done or not t.get('done')]
    return sorted(docs, key=lambda t: (bool(t.get('done')), not t.get('due'), t.get('due') or '', t.get('createdAt', '')))


def add_todo(db, uid, text, now, due=None, notes=None):
    """Add a todo. Saves immediately: todos skip the dry run that workouts have."""
    if not str(text).strip():
        return {'ok': False, 'errors': ['text is empty']}
    todo = {'text': str(text).strip(), 'done': False, 'createdAt': _iso(now)}
    todo.update({k: v for k, v in (('due', due), ('notes', notes)) if v})
    ref = collection(db, uid, 'todos').document(f"todo_{int(now.timestamp() * 1000)}")
    if ref.get().exists:
        return {'ok': False, 'errors': [f'users/{uid}/todos/{ref.get().id} already exists']}
    ref.set(todo)
    return {'ok': True, 'docId': ref.get().id, 'todo': todo}


def update_todo(db, uid, doc_id, changes, now):
    """Change a todo's text, done, due or notes. None leaves a field as is; '' clears due or notes."""
    ref = collection(db, uid, 'todos').document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'users/{uid}/todos/{doc_id} not found']}
    old = snap.to_dict()
    new = dict(old)
    for k, v in changes.items():
        if k not in TODO_FIELDS:
            return {'ok': False, 'errors': [f'unknown field {k!r} (allowed: {", ".join(TODO_FIELDS)})']}
        if v is None:
            continue
        if v == '' and k in ('due', 'notes'):
            new.pop(k, None)
        else:
            new[k] = v
    if not str(new.get('text', '')).strip():
        return {'ok': False, 'errors': ['text is empty']}
    if new.get('done') and not old.get('done'):
        new['doneAt'] = _iso(now)
    elif not new.get('done'):
        new.pop('doneAt', None)
    ref.set(new)
    return {'ok': True, 'docId': doc_id, 'todo': new, 'changes': diff(old, new)}


def delete_todo(db, uid, doc_id):
    ref = collection(db, uid, 'todos').document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'users/{uid}/todos/{doc_id} not found']}
    ref.delete()
    return {'ok': True, 'deleted': {'docId': doc_id, **snap.to_dict()}}


# Days (#156): the daily loop the Day page (fe/day.html) writes, one doc per local date at users/{uid}/days/{date}:
# {date, grat[], strive[], watch[], wilos[], notes[{at, text}], score{"Wilos:<text>": y|m|n}, tomorrow[], retro?, updatedAt}.
DAY_LISTS = ('grat', 'strive', 'watch', 'wilos', 'tomorrow')
DAY_FIELDS = DAY_LISTS + ('retro',)
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def get_day(db, uid, date):
    if not _DATE.match(str(date)):
        return {'ok': False, 'errors': [f'date {date!r} is not YYYY-MM-DD']}
    snap = collection(db, uid, 'days').document(date).get()
    return {'ok': True, 'date': date, 'exists': snap.exists, 'day': snap.to_dict() if snap.exists else {}}


def recent_days(db, uid, limit=7):
    """The latest days with a note, newest first."""
    docs = sorted(((d.id, d.to_dict()) for d in collection(db, uid, 'days').stream()), reverse=True)
    return [{'date': k, **v} for k, v in docs[:max(1, min(int(limit), 60))]]


def update_day(db, uid, date, changes, now):
    """Set lists (grat, strive, watch, wilos, tomorrow) and/or retro on a day. None leaves a field as is;
    a list replaces the whole list; '' clears retro. Notes and score are the user's, so they're never touched."""
    if not _DATE.match(str(date)):
        return {'ok': False, 'errors': [f'date {date!r} is not YYYY-MM-DD']}
    ref = collection(db, uid, 'days').document(date)
    snap = ref.get()
    old = snap.to_dict() if snap.exists else {'date': date, 'notes': [], 'score': {}}
    new = dict(old)
    for k, v in changes.items():
        if k not in DAY_FIELDS:
            return {'ok': False, 'errors': [f'unknown field {k!r} (allowed: {", ".join(DAY_FIELDS)})']}
        if v is None:
            continue
        if k == 'retro':
            if str(v).strip():
                new['retro'] = str(v).strip()
            else:
                new.pop('retro', None)
        elif not isinstance(v, list):
            return {'ok': False, 'errors': [f'{k} must be a list of strings']}
        else:
            new[k] = [str(s).strip() for s in v if str(s).strip()]
    changed = diff(old, new)
    new['updatedAt'] = _iso(now)
    ref.set(new)
    return {'ok': True, 'date': date, 'day': new, 'changes': changed}


# Events (#168): the user's appointments, one doc each at users/{uid}/events/{id}:
# {date: YYYY-MM-DD, time?: HH:MM (24 h; none = all day), text, notes?, createdAt, updatedAt}.
# The Week page (fe/week.html) writes the same shape. No repeats, end times or reminders yet.
EVENT_FIELDS = ('date', 'time', 'text', 'notes')
_TIME = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _event_errors(e):
    errors = []
    try:
        if not _DATE.match(str(e.get('date'))):
            raise ValueError
        datetime.fromisoformat(e['date'])
    except ValueError:
        errors.append(f"date {e.get('date')!r} is not a YYYY-MM-DD date")
    if 'time' in e and not _TIME.match(str(e['time'])):
        errors.append(f"time {e['time']!r} is not HH:MM (24 hour, e.g. 09:30 or 14:00)")
    if not str(e.get('text', '')).strip():
        errors.append('text is empty')
    return errors


def events(db, uid, start, days=7):
    """Events from `start` (YYYY-MM-DD) for `days` days (at most 62), by day, then all-day ones, then by time."""
    try:
        if not _DATE.match(str(start)):
            raise ValueError
        first = datetime.fromisoformat(start).date()
    except ValueError:
        return {'ok': False, 'errors': [f'start {start!r} is not a YYYY-MM-DD date']}
    end = (first + timedelta(days=max(1, min(int(days), 62)) - 1)).isoformat()
    docs = [{'docId': d.id, **d.to_dict()} for d in collection(db, uid, 'events').stream()]
    docs = [e for e in docs if start <= e.get('date', '') <= end]
    docs.sort(key=lambda e: (e['date'], e.get('time', ''), e.get('createdAt', '')))
    return {'ok': True, 'start': start, 'end': end, 'events': docs}


def add_event(db, uid, date, text, now, time=None, notes=None):
    """Add an event. Saves immediately, like todos."""
    event = {'date': date, 'text': str(text).strip(), 'createdAt': _iso(now), 'updatedAt': _iso(now)}
    event.update({k: str(v).strip() for k, v in (('time', time), ('notes', notes)) if v and str(v).strip()})
    errors = _event_errors(event)
    if errors:
        return {'ok': False, 'errors': errors}
    ref = collection(db, uid, 'events').document(f"event_{int(now.timestamp() * 1000)}")
    if ref.get().exists:
        return {'ok': False, 'errors': [f'users/{uid}/events/{ref.get().id} already exists']}
    ref.set(event)
    return {'ok': True, 'docId': ref.get().id, 'event': event}


def update_event(db, uid, doc_id, changes, now):
    """Change an event's date, time, text or notes. None leaves a field as is; '' clears time (all day) or notes."""
    ref = collection(db, uid, 'events').document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'users/{uid}/events/{doc_id} not found']}
    old = snap.to_dict()
    new = dict(old)
    for k, v in changes.items():
        if k not in EVENT_FIELDS:
            return {'ok': False, 'errors': [f'unknown field {k!r} (allowed: {", ".join(EVENT_FIELDS)})']}
        if v is None:
            continue
        if not str(v).strip() and k in ('time', 'notes'):
            new.pop(k, None)
        else:
            new[k] = str(v).strip()
    errors = _event_errors(new)
    if errors:
        return {'ok': False, 'errors': errors}
    changed = diff(old, new)
    new['updatedAt'] = _iso(now)
    ref.set(new)
    return {'ok': True, 'docId': doc_id, 'event': new, 'changes': changed}


def delete_event(db, uid, doc_id):
    ref = collection(db, uid, 'events').document(doc_id)
    snap = ref.get()
    if not snap.exists:
        return {'ok': False, 'errors': [f'users/{uid}/events/{doc_id} not found']}
    ref.delete()
    return {'ok': True, 'deleted': {'docId': doc_id, **snap.to_dict()}}


# The coaching profile (#48): what's personal to this user, as opposed to the generic method in wilo/coach.md.
# Loose on purpose: free-text sections, formalized only once real use shows what's needed.
PROFILE_SECTIONS = ('preferences', 'limitations', 'plan', 'notes')


def _profile_ref(db, uid):
    return collection(db, uid, 'coach').document('profile')


def profile(db, uid):
    """The user's coaching profile. A new user has none yet: empty sections, exists=False."""
    snap = _profile_ref(db, uid).get()
    doc = snap.to_dict() if snap.exists else {}
    return {'exists': snap.exists, 'profile': {k: doc.get(k, '') for k in PROFILE_SECTIONS},
            'updatedAt': doc.get('updatedAt')}


def update_profile(db, uid, new, write, now):
    """Edit the profile: each section passed replaces that section (free text, '' empties it); sections left out
    stay as they are. Returns the changes; a dry run unless write is True."""
    unknown = sorted(set(new) - set(PROFILE_SECTIONS))
    if unknown:
        return {'ok': False, 'errors': [f'unknown section {k!r} (allowed: {", ".join(PROFILE_SECTIONS)})' for k in unknown]}
    bad = [k for k, v in new.items() if not isinstance(v, str)]
    if bad:
        return {'ok': False, 'errors': [f'{k} must be text' for k in bad]}
    path = f'users/{uid}/coach/profile'
    old = profile(db, uid)['profile']
    doc = {k: new[k].strip() if k in new else old[k] for k in PROFILE_SECTIONS}
    changes = diff(old, doc)
    if not write or not changes:
        return {'ok': True, 'dryRun': not write, 'path': path, 'changes': changes}
    ref = _profile_ref(db, uid)
    ref.set({**{k: v for k, v in doc.items() if v}, 'updatedAt': _iso(now)})
    return {'ok': True, 'path': path, 'changes': changes}


# ---- personal records (#236) -------------------------------------------------
# A set is a PR unless an earlier set of the same exercise was at least as heavy AND at least as many reps
# (Thom's rule: best 20x10, then 20x11 and 25x10 are PRs, 20x9 isn't). Bodyweight (0 lbs) and timed (reps are
# seconds) work the same way. users/{uid}/coach/records keeps, per exercise, only the sets nothing beats, so it
# stays small: the tracker reads it once on Finish (fe/index.html mergeRecords, the same rule) and writes it back.
# Left and right are tracked separately (a custom value of l / left / r / right); other custom values are ignored
# (real data: "r 15 s" vs "r 15s", "puah"). Typos skipped: a weighted set of over 100 reps ("45x703").
# This side only backfills.

def record_key(name, custom=''):
    """Exercise name (+ custom value), case and spacing ignored."""
    norm = lambda s: re.sub(r'\s+', ' ', str(s or '').strip().lower())
    return f'{norm(name)}|{norm(custom)}'


def _num(v):
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return 0
    return int(n) if n.is_integer() else n


def _side(custom):
    """'left' / 'right' for a side-like custom value, else ''."""
    v = str(custom or '').strip().lower()
    return 'left' if v in ('l', 'left') else 'right' if v in ('r', 'right') else ''


def _front(points):
    """The (lbs, reps) points no other point beats, lightest first."""
    out = []
    for p in points:
        if any(q[0] >= p[0] and q[1] >= p[1] for q in out):
            continue
        out = [q for q in out if not (p[0] >= q[0] and p[1] >= q[1])] + [p]
    return sorted(out)


def merge_records(records, log):
    """Fold one workout's log into the records. Returns (new records, PRs). An exercise done for the first time
    sets its records but reports no PR (otherwise a new user's first workout is all PRs)."""
    groups = {}
    for ex in log:
        if ex.get('removed'):
            continue
        for s in ex.get('sets') or []:
            reps, lbs = _num(s.get('reps')), _num(s.get('lbs'))
            if not s.get('done') or reps <= 0 or (lbs > 0 and reps > 100):
                continue
            custom = _side(s.get('custom')) if ex.get('custom_name') else ''
            g = groups.setdefault(record_key(ex.get('name'), custom), {'name': ex.get('name', ''), 'custom': custom, 'pts': []})
            g['pts'].append((lbs, reps))
    out, prs = dict(records), []
    for key, g in groups.items():
        old = [(p['lbs'], p['reps']) for p in records.get(key, [])]
        if old:
            prs += [{'name': g['name'], 'custom': g['custom'], 'lbs': lbs, 'reps': reps} for lbs, reps in _front(g['pts'])
                    if not any(q[0] >= lbs and q[1] >= reps for q in old)]
        out[key] = [{'lbs': lbs, 'reps': reps} for lbs, reps in _front(old + g['pts'])]
    return out, prs


def records_from_history(db, uid):
    """The records doc built from every logged workout, oldest first (one read per workout doc)."""
    records = {}
    for w in sorted(_logged(db, uid), key=when):
        records, _ = merge_records(records, w['log'])
    return records


def backfill_records(db, uids, write, now):
    """Build users/{uid}/coach/records for each uid. A dry run (counts only) unless write is True."""
    out = []
    for uid in uids:
        records = records_from_history(db, uid)
        if write and records:
            collection(db, uid, 'coach').document('records').set({'exercises': records, 'updatedAt': _iso(now)})
        out.append({'uid': uid, 'exercises': len(records), 'sets': sum(len(v) for v in records.values())})
    return {'ok': True, 'dryRun': not write, 'users': out}


# ---- what the tracker reads and writes (#241: through wilo/api.py instead of Firestore in the browser) -----
# The same limits firestore.rules puts on the browser today: the tracker writes only the log, status, timestamps
# and rating of a workout, may create a workout with no plan, and never deletes one.

TRACKER_FIELDS = ('log', 'logBase', 'status', 'updatedAt', 'finishedAt', 'rating')


def tracker_workouts(db, uid, start=None, end=None):
    """Whole workout docs with docId, newest first; only those assigned for a day in [start, end] when given
    (YYYY-MM-DD)."""
    day = lambda w: str(w.get('assignedFor') or '')[:10]
    return [w for w in workouts(db, uid) if (not start or day(w) >= start) and (not end or day(w) <= end)]


def save_log(db, uid, doc_id, fields):
    """Update a workout's log, status, timestamps or rating. Errors if the doc is missing (the tracker then
    creates it with create_logged) or a field is outside TRACKER_FIELDS."""
    bad = sorted(set(fields) - set(TRACKER_FIELDS))
    if bad:
        return {'ok': False, 'errors': [f'{k}: the tracker may not change it' for k in bad]}
    if 'status' in fields and fields['status'] not in STATUSES:
        return {'ok': False, 'errors': [f'status: one of {", ".join(STATUSES)}']}
    ref = collection(db, uid, WORKOUTS).document(doc_id)
    if not ref.get().exists:
        return {'ok': False, 'notFound': True, 'errors': [f'users/{uid}/{WORKOUTS}/{doc_id} not found']}
    ref.update(fields)
    return {'ok': True, 'docId': doc_id}


def create_logged(db, uid, doc_id, doc):
    """A workout logged with no plan: empty plan, diffs and exercises; status in progress or done. Never overwrites."""
    if any(doc.get(k) not in ([], None) for k in ('plan', 'diffs', 'exercises')):
        return {'ok': False, 'errors': ['a logged workout has no plan (plan, diffs and exercises must be empty)']}
    if doc.get('status') not in ('in progress', 'done'):
        return {'ok': False, 'errors': ['status: in progress or done']}
    ref = collection(db, uid, WORKOUTS).document(doc_id)
    if ref.get().exists:
        return {'ok': False, 'exists': True, 'errors': [f'users/{uid}/{WORKOUTS}/{doc_id} already exists']}
    ref.set({**doc, 'plan': [], 'diffs': [], 'exercises': []})
    return {'ok': True, 'docId': doc_id}


def get_records(db, uid):
    """users/{uid}/coach/records (#236): {'exercises': {key: [{lbs, reps}]}, 'updatedAt'}, or {} before the first."""
    snap = collection(db, uid, 'coach').document('records').get()
    return snap.to_dict() if snap.exists else {}


def set_records(db, uid, exercises, now):
    """Replace the records (the tracker merges on Finish, fe/index.html mergeRecords). Checks the shape only."""
    ok = isinstance(exercises, dict) and all(
        isinstance(k, str) and isinstance(v, list) and all(
            isinstance(p, dict) and set(p) == {'lbs', 'reps'} and all(
                isinstance(p[f], (int, float)) and not isinstance(p[f], bool) for f in ('lbs', 'reps')) for p in v)
        for k, v in exercises.items())
    if not ok:
        return {'ok': False, 'errors': ['exercises: {"<name>|<side>": [{"lbs": n, "reps": n}, ...]}']}
    collection(db, uid, 'coach').document('records').set({'exercises': exercises, 'updatedAt': _iso(now)})
    return {'ok': True}




def main(argv=None):
    p = argparse.ArgumentParser(description='Read and write WILO workouts.')
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('recent')
    r.add_argument('--status', choices=STATUSES)
    r.add_argument('--limit', type=int, default=5)
    sub.add_parser('get').add_argument('doc_id')
    a = sub.add_parser('assign')
    a.add_argument('file', help='workout JSON file, or - for stdin')
    a.add_argument('--write', action='store_true', help='post it (default is a dry run)')
    c = sub.add_parser('change')
    c.add_argument('doc_id')
    c.add_argument('file', help='JSON list of ops, or - for stdin')
    c.add_argument('--write', action='store_true', help='save it (default is a dry run)')
    h = sub.add_parser('history')
    h.add_argument('name', help='exercise name; loose match (case, spacing, punctuation, plurals, word order)')
    h.add_argument('--limit', type=int, default=5)
    sub.add_parser('names')
    b = sub.add_parser('records', help='backfill users/{uid}/coach/records from workout history (#236)')
    b.add_argument('--all', action='store_true', help='every user, not just the one in config')
    b.add_argument('--write', action='store_true', help='save it (default is a dry run)')
    g = sub.add_parser('pg-backfill', help='copy all of Firestore into Postgres at $DATABASE_URL (#241)')
    g.add_argument('--write', action='store_true', help='copy it (default: count docs and reads only)')
    g.add_argument('--force', action='store_true', help='copy even if it costs more reads than the daily budget')
    args = p.parse_args(argv)

    if args.cmd == 'pg-backfill':  # always Firestore -> Postgres, whatever WILO_DB says
        from wilo import pg
        fs = firestore_client()
        out = pg.backfill(fs, postgres_client() if args.write else None, args.write, args.force)
        print(json.dumps(out, indent=2, default=str))
        return 0 if out['ok'] else 1

    db, uid, now = connect(), CONFIG['uid'], datetime.now(timezone.utc)  # the command line acts as the user in config
    read = lambda f: json.loads(sys.stdin.read() if f == '-' else Path(f).read_text())
    if args.cmd == 'recent':
        out = recent(db, uid, args.status, args.limit)
    elif args.cmd == 'get':
        out = get(db, uid, args.doc_id)
    elif args.cmd == 'history':
        out = history(db, uid, args.name, args.limit)
    elif args.cmd == 'names':
        out = names(db, uid)
    elif args.cmd == 'records':
        uids = [d.id for d in db.collection('users').list_documents()] if args.all else [uid]
        out = backfill_records(db, uids, args.write, now)
    elif args.cmd == 'change':
        out = change(db, uid, args.doc_id, read(args.file), args.write, now)
    else:
        out = assign(db, uid, read(args.file), args.write, now)

    print(json.dumps(out, indent=2, default=str))
    return 1 if isinstance(out, dict) and out.get('ok') is False else 0


if __name__ == '__main__':
    sys.exit(main())
