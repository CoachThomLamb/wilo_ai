"""
Read and write workouts and the coaching profile (#48) in Postgres (#241, WILO_DATABASE_URL), and todos (#64),
days (#156) and events (#168) in Firestore under users/{uid}/. Only workouts have CLI commands so far.

A workout is rows (migrations/001_training.sql): training.workouts, its workout_exercises and their sets. A set holds
the plan (planned_*) and what was done (lbs, reps, seconds, tags, done) side by side, so the coach and the tracker
never overwrite each other: the coach writes a workout's name and date, its exercises' name, cue, timed,
rest_seconds and tag_keys, and the planned_* columns (assign, change); the tracker writes what was done, the status
and the rating (save_log). Nothing that holds training is deleted: a removed exercise stays with status 'removed'.
Every write goes through wilo/training.py write(), so every change is a line in training.edits.

The coach's tools (wilo/mcp_server.py) take and return these rows, workouts and exercises by their ids. The shapes
they take are the tools' parameter schemas; Postgres' constraints catch the rest. Writes are dry runs unless write
is True: a dry run makes the change in a transaction and rolls it back, so it shows exactly what a write would do.

The tracker (wilo/tracker_api.py) reads one doc per workout built from the same rows (tracker_workouts): the plan as
it is now (`exercises`) and its log. It keys workouts by doc_id and exercises by ex_key (its exId).

What the coach reads is trimmed (#143: every tool result is resent on each later call of a chat): no empty fields,
at most MAX_LIST workouts, and the short answers (summary, current) are text. Output is JSON on stdout.

    .venv/bin/python -m wilo.data recent [--status planned|"in progress"|done] [--limit N]
    .venv/bin/python -m wilo.data get <workout id>
    .venv/bin/python -m wilo.data history <exercise name> [--limit N]
    .venv/bin/python -m wilo.data names

WILO_DATABASE_URL is the Postgres they read; the command line acts as the user in config/wilo.json.
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from wilo import training

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / 'config' / 'wilo.json').read_text())
STATUSES = ('planned', 'in progress', 'done')
MAX_LIST = 7  # reads for the coach are capped: every result stays in the chat (#143)


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def doc_id(name, now):
    """Tracker-style ID, e.g. 06-oct-07:11-legs-."""
    slug = re.sub(r'\s+', '-', (name or 'workout')[:5].lower())
    return f"{now.astimezone().strftime('%d-%b-%H:%M').lower()}-{slug}"


def connect():
    """Firestore: days, events and todos (and the Firebase app the sign-in checks need)."""
    import firebase_admin
    from firebase_admin import credentials, firestore
    key = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS') or os.path.expanduser(CONFIG['credentials'])
    # No key file (e.g. on Cloud Run): use the environment's own identity, so no JSON key ships in the container.
    cred = credentials.Certificate(key) if os.path.exists(key) else credentials.ApplicationDefault()
    if not firebase_admin._apps:
        firebase_admin.initialize_app(cred, {'projectId': CONFIG['project']})
    return firestore.client(database_id=CONFIG['database'])


def collection(db, uid, name):
    return db.collection('users').document(uid).collection(name)


def connect_pg(url=None):
    """Postgres (#241) at url or $WILO_DATABASE_URL, migrations applied."""
    from wilo import pg
    url = url or os.environ.get('WILO_DATABASE_URL')
    if not url:
        raise RuntimeError('WILO_DATABASE_URL is not set: workouts and the profile live in Postgres')
    return pg.connect(url)


def _rows(conn, query, args):
    from psycopg.rows import dict_row
    return conn.cursor(row_factory=dict_row).execute(query, args).fetchall()


def _day(value):
    """A date given as YYYY-MM-DD (or a timestamp starting with one) as a date, or None if it isn't one."""
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---- reading the rows --------------------------------------------------------
# Every query is filtered by uid.

def _load(conn, uid, workout_id=None, doc_id=None):
    """The user's workouts (only workout_id's or doc_id's if given) as their rows: each workout row with
    `exercises` (its workout_exercises rows by position, each with its `sets` rows by position), in three queries
    whatever the count. Also on each workout: changes, the coach's changes to the plan (counted from training.edits,
    one per change_workout), and log_base, how many of them came before the tracker's last save, i.e. what its log
    has merged in, so the tracker merges only newer ones."""
    where, args = 'w.uid = %s', [uid]
    if workout_id is not None:
        where, args = where + ' AND w.id = %s', args + [workout_id]
    if doc_id is not None:
        where, args = where + ' AND w.doc_id = %s', args + [doc_id]
    coach = "(e.reason = 'change_workout' OR (e.source = 'import' AND e.by = 'wilo'))"
    ws = _rows(conn, f'SELECT w.*, (SELECT count(DISTINCT e.at) FROM training.edits e WHERE e.workout_id = w.id AND {coach}) '
                     f'AS changes, (SELECT count(DISTINCT e.at) FROM training.edits e WHERE e.workout_id = w.id AND {coach} '
                     "AND e.at <= (SELECT max(t.at) FROM training.edits t WHERE t.workout_id = w.id AND t.source = 'tracker')) "
                     f'AS log_base FROM training.workouts w WHERE {where} ORDER BY w.id', args)
    exs, sets = {}, {}
    for x in _rows(conn, 'SELECT we.* FROM training.workout_exercises we JOIN training.workouts w '
                         f'ON w.id = we.workout_id WHERE {where} ORDER BY we.position, we.id', args):
        exs.setdefault(x['workout_id'], []).append({**x, 'sets': []})
    for s in _rows(conn, 'SELECT s.* FROM training.sets s JOIN training.workout_exercises we ON we.id = '
                         's.workout_exercise_id JOIN training.workouts w ON w.id = we.workout_id '
                         f'WHERE {where} ORDER BY s.position, s.id', args):
        sets.setdefault(s['workout_exercise_id'], []).append(s)
    for w in ws:
        w['exercises'] = exs.get(w['id'], [])
        for x in w['exercises']:
            x['sets'] = sets.get(x['id'], [])
    return ws


def _one(conn, uid, workout_id):
    found = _load(conn, uid, workout_id=workout_id)
    return found[0] if found else None


def _when(w):
    """What to sort a workout row by: when it was finished, else last logged, else the day it's for."""
    t = w['finished_at'] or w['updated_at']
    return _iso(t) if t else (w['date'].isoformat() if w['date'] else '')


def _logged(s):
    """Whether anything was logged on a set row."""
    return s['done'] or any(s[c] is not None for c in ('lbs', 'reps', 'seconds')) or bool(s['tags'])


def _trim(d):
    """No null, empty or false fields; numbers as plain JSON numbers."""
    return {k: training._json(v) for k, v in d.items() if v is not False and v not in (None, '', [], {})}


PLAN_COLUMNS = ('planned_lbs', 'planned_reps', 'planned_seconds', 'planned_tags')
DONE_COLUMNS = ('lbs', 'reps', 'seconds', 'tags', 'done')


def _shown_set(s, columns=('id',) + PLAN_COLUMNS + DONE_COLUMNS):
    return _trim({c: s[c] for c in columns})


def _shown_exercise(x, columns=('id',) + PLAN_COLUMNS + DONE_COLUMNS):
    """An exercise row as the coach reads it. status only when not active; origin only when the user added it in the
    tracker (the coach changes only the plan's exercises)."""
    out = _trim({'id': x['id'], 'name': x['typed_name'], 'cue': x['cue'], 'note': x['note'], 'timed': x['timed'],
                 'rest_seconds': x['rest_seconds'], 'tag_keys': x['tag_keys'], 'media': x['media'],
                 'status': x['status'] if x['status'] != 'active' else None,
                 'origin': 'user' if x['origin'] == 'user' else None})
    out['sets'] = [_shown_set(s, columns) for s in x['sets'] if s['planned'] or _logged(s)]
    return out


def _shown(w, brief=False):
    """A workout as the coach reads it: the workout row, its exercises and their sets, trimmed. brief (in a list):
    no exercise taken out with nothing logged, and a done workout's sets without their planned_* columns."""
    out = _trim({'id': w['id'], 'name': w['name'], 'date': w['date'] and w['date'].isoformat(), 'status': w['status'],
                 'rating': w['rating'], 'note': w['note'], 'started_at': w['started_at'] and _iso(w['started_at']),
                 'finished_at': w['finished_at'] and _iso(w['finished_at']), 'changes': w['changes'] or None})
    xs = w['exercises']
    if brief:
        xs = [x for x in xs if x['status'] == 'active' or any(_logged(s) for s in x['sets'])]
    columns = ('id',) + DONE_COLUMNS if brief and w['status'] == 'done' else ('id',) + PLAN_COLUMNS + DONE_COLUMNS
    out['exercises'] = [_shown_exercise(x, columns) for x in xs]
    return out


def recent(conn, uid, status, limit):
    """Workouts for the coach, at most MAX_LIST. Planned: earliest day first, so today's is first (#138: newest
    first hid today behind a week of later plans). Otherwise newest first."""
    ws = [w for w in _load(conn, uid) if not status or w['status'] == status]
    if status == 'planned':
        ws.sort(key=lambda w: (w['date'] or date.max, w['id']))
    else:
        ws.sort(key=_when, reverse=True)
    return [_shown(w, brief=True) for w in ws[:min(limit, MAX_LIST)]]


def get(conn, uid, workout_id):
    """One workout, every exercise (taken out ones too, with their status) and every set."""
    w = _one(conn, uid, workout_id)
    return _shown(w) if w else {'ok': False, 'errors': [f'no workout {workout_id}']}


# ---- the coach's writes (#241) ------------------------------------------------
# One transaction per call; a dry run rolls it back. Wilo's edits (by 'wilo', source 'chat') are linked to the chat
# turn behind them when the tracker's chat made them (training.CHAT_TURN).

class Refused(ValueError):
    """A change that doesn't fit (no such exercise, a done workout, ...): nothing is written."""


def _coach(reason):
    thread, turn = training.CHAT_TURN.get()
    return training.Who('wilo', 'chat', chat_thread_id=thread, chat_turn=turn, reason=reason)


def _apply(conn, write, change):
    """Run change() in a transaction and keep it only if write. Returns {'ok': True, 'dryRun'?: True, **what change()
    returned}, or {'ok': False, 'errors': [...]} when it was refused or Postgres refused a value (a constraint, a bad
    type): then nothing is kept."""
    import psycopg
    out = {}
    try:
        with conn.transaction() as tx:
            out = change()
            if not write:
                raise psycopg.Rollback(tx)
    except (Refused, LookupError) as e:
        return {'ok': False, 'errors': [str(e).strip("'")]}
    except psycopg.Error as e:
        return {'ok': False, 'errors': [(e.diag.message_primary or str(e)) + (f' ({e.diag.message_detail})' if e.diag.message_detail else '')]}
    return {'ok': True, **({} if write else {'dryRun': True}), **out}


def _planned(s):
    """A set as given to assign / change, as a row's planned columns."""
    return {'planned': True, 'planned_lbs': s.get('lbs'), 'planned_reps': s.get('reps'),
            'planned_seconds': s.get('seconds'), 'planned_tags': s.get('tags') or {}}


EXERCISE_COLUMNS = {'name': 'typed_name', 'cue': 'cue', 'timed': 'timed', 'rest_seconds': 'rest_seconds',
                    'tag_keys': 'tag_keys'}  # what the coach writes on an exercise -> its column


def _exercise_columns(x):
    out = {col: x[k] for k, col in EXERCISE_COLUMNS.items() if k in x}
    if 'cue' in out:
        out['cue'] = out['cue'] or None
    if 'timed' in out:
        out['timed'] = bool(out['timed'])
    if 'tag_keys' in out:
        out['tag_keys'] = list(out['tag_keys'] or [])
    return out


def _add_exercise(conn, who, workout_id, x, position, ex_key):
    ex_id = training.write(conn, who, 'workout_exercise', workout_id=workout_id, ex_key=ex_key, position=position,
                           origin='plan', **_exercise_columns(x))
    for i, s in enumerate(x.get('sets') or []):
        training.write(conn, who, 'set', workout_exercise_id=ex_id, position=i, **_planned(s))
    return ex_id


def _plan_sets(conn, who, ex_id, sets):
    """An exercise's planned sets become `sets`, by position. A set row past them is no longer planned; whatever was
    logged on it stays."""
    rows = [r[0] for r in conn.execute(
        'SELECT id FROM training.sets WHERE workout_exercise_id = %s ORDER BY position, id', [ex_id])]
    for i, s in enumerate(sets):
        if i < len(rows):
            training.write(conn, who, 'set', rows[i], **_planned(s))
        else:
            training.write(conn, who, 'set', workout_exercise_id=ex_id, position=i, **_planned(s))
    for set_id in rows[len(sets):]:
        training.write(conn, who, 'set', set_id, planned=False, planned_lbs=None, planned_reps=None,
                       planned_seconds=None, planned_tags={})


def _outline(conn, uid, workout_id, known=None):
    """What assign and change return: the workout and its plan's exercises (id, name, number of planned sets), not
    the whole workout back (#143). known: in a dry run, the exercise ids that already existed; new ones have no id
    yet (theirs is rolled back)."""
    w = _one(conn, uid, workout_id)
    out = {'id': w['id'], 'name': w['name'], 'date': w['date'].isoformat() if w['date'] else None, 'status': w['status'],
           'exercises': [{'id': x['id'], 'name': x['typed_name'], 'sets': sum(s['planned'] for s in x['sets'])}
                         for x in w['exercises'] if x['origin'] != 'user' and x['status'] == 'active']}
    if known is not None:
        out = {k: v for k, v in out.items() if k != 'id' or w['id'] in known}
        out['exercises'] = [x if x['id'] in known else {k: v for k, v in x.items() if k != 'id'}
                            for x in out['exercises']]
    return out


def assign(conn, uid, day, name, exercises, write, now):
    """Plan a new workout for `day`: its training.workouts row (planned, by Wilo), its exercises and their planned
    sets, in one transaction. exercises: [{name, cue?, timed?, rest_seconds?, tag_keys?, sets: [{lbs?, reps?,
    seconds?, tags?}]}], in order. The same name for the same day within the same minute is refused as a repeat;
    for another day it gets its own doc id (#287). Returns the outline. Dry run unless write."""
    day = _day(day)
    if day is None:
        return {'ok': False, 'errors': ['date: YYYY-MM-DD']}

    def change():
        key = doc_id(name, now)
        for n in range(1, 10):
            k = key if n == 1 else f'{key}-{n}'
            taken = conn.execute('SELECT date FROM training.workouts WHERE uid = %s AND doc_id = %s', [uid, k]).fetchone()
            if taken is None:
                break
            if taken[0] == day:
                raise Refused(f'{name!r} for {day} was just planned; this looks like a repeat')
        else:
            raise Refused('too many workouts with this name this minute')
        who = _coach('assign_workout')
        wid = training.write(conn, who, 'workout', uid=uid, doc_id=k, name=name, date=day, status='planned',
                             source='wilo', planned_by='wilo', created_at=now)
        for i, x in enumerate(exercises):
            _add_exercise(conn, who, wid, x, i, f'x{i + 1}')
        return _outline(conn, uid, wid, None if write else set())
    return _apply(conn, write, change)


def _changeable(conn, uid, workout_id):
    w = _one(conn, uid, workout_id)
    if w is None:
        raise Refused(f'no workout {workout_id}')
    if w['status'] == 'done':
        raise Refused(f'workout {workout_id} is done; its plan is history until reopened (reopen_workout)')
    return w


def change(conn, uid, workout_id, ops, write, now, name=None, day=None):
    """Change a planned or in-progress workout: its name and date, and its plan's exercises with ops, in order:
        {op: add, exercise: {...as assign takes}, position?}   a new exercise, at position (0 = first) or last
        {op: remove, exercise_id}                              taken out (the row stays, status removed)
        {op: move, exercise_id, position}
        {op: set, exercise_id, name?, cue?, timed?, rest_seconds?, tag_keys?, sets?}   sets: the new planned sets
    Exercises are the plan's (not ones the user added in the tracker), by their ids. What the user logged is never
    touched. One transaction. Returns the outline. Dry run unless write."""
    if day is not None and _day(day) is None:
        return {'ok': False, 'errors': ['date: YYYY-MM-DD']}

    def change():
        w = _changeable(conn, uid, workout_id)
        if not ops and name is None and day is None:
            raise Refused('nothing to change')
        known = {x['id'] for x in w['exercises']} | {w['id']}
        who = _coach('change_workout')
        fields = {k: v for k, v in (('name', name), ('date', _day(day) if day is not None else None)) if v is not None}
        if fields:
            training.write(conn, who, 'workout', w['id'], **fields)
        plan = [x['id'] for x in w['exercises'] if x['origin'] != 'user' and x['status'] == 'active']
        keys = [int(x['ex_key'][1:]) for x in w['exercises'] if re.fullmatch(r'x\d+', x['ex_key'] or '')]
        next_key = max(keys, default=0) + 1
        for i, op in enumerate(ops):
            if op['op'] == 'add':
                at = min(op.get('position', len(plan)), len(plan))
                plan.insert(at, _add_exercise(conn, who, w['id'], op['exercise'], at, f'x{next_key}'))
                next_key += 1
                continue
            ex_id = op['exercise_id']
            if ex_id not in plan:
                raise Refused(f'ops/{i}: exercise {ex_id} is not in this workout\'s plan')
            if op['op'] == 'remove':
                plan.remove(ex_id)
                training.write(conn, who, 'workout_exercise', ex_id, status='removed')
            elif op['op'] == 'move':
                plan.remove(ex_id)
                plan.insert(min(op['position'], len(plan)), ex_id)
            elif op['op'] == 'set':
                columns = _exercise_columns(op)
                if columns:
                    training.write(conn, who, 'workout_exercise', ex_id, **columns)
                if 'sets' in op:
                    _plan_sets(conn, who, ex_id, op['sets'] or [])
            else:
                raise Refused(f'ops/{i}: op is add, remove, move or set')
        for i, ex_id in enumerate(plan):
            training.write(conn, who, 'workout_exercise', ex_id, position=i)
        return _outline(conn, uid, w['id'], None if write else known)
    return _apply(conn, write, change)


def reopen(conn, uid, workout_id, write, now):
    """A done workout back to in progress, the same as tapping Done ✓ in the tracker (#237, #250): what was logged,
    finished_at and the rating stay, and change works on it again. Dry run unless write."""
    def change():
        w = _one(conn, uid, workout_id)
        if w is None:
            raise Refused(f'no workout {workout_id}')
        if w['status'] != 'done':
            raise Refused(f'workout {workout_id} is {w["status"]}, not done; nothing to reopen')
        training.write(conn, _coach('reopen_workout'), 'workout', w['id'], status='in progress', updated_at=now)
        return {'id': w['id'], 'status': 'in progress'}
    return _apply(conn, write, change)


def delete_workout(conn, uid, workout_id, write):
    """Delete a workout that holds no training: not done, and no set done on an exercise still in it. A plan made by
    mistake can be made again; logged sets can't, so those workouts are refused. Its rows and edit lines go with it.
    Returns the deleted workout (so the chat keeps a copy). Dry run unless write."""
    def change():
        w = _one(conn, uid, workout_id)
        if w is None:
            raise Refused(f'no workout {workout_id}')
        if w['status'] == 'done':
            raise Refused(f'workout {workout_id} is done; its training is history and is not deleted')
        if any(s['done'] for x in w['exercises'] if x['status'] != 'removed' for s in x['sets']):
            raise Refused(f'workout {workout_id} has logged sets; it is not deleted')
        conn.execute('DELETE FROM training.workouts WHERE uid = %s AND id = %s', [uid, w['id']])
        return {'deleted': _shown(w)}
    return _apply(conn, write, change)


# ---- the tracker's docs (#241, wilo/tracker_api.py) -------------------------------
# One doc per workout, built from the rows: the plan as it is now (exercises: the plan's rows still active, with
# their planned sets) and the log (every row the user could see, none for a planned workout, with what was logged).
# The tracker matches exercises by exId (ex_key). `changes` counts the coach's changes; logBase is what its log has
# merged in. The summary, current and records reads below use the same docs.

def _tag_key(x):
    """The tracker's custom column (custom_name) of an exercise in its log, or None."""
    return (x.get('custom_name') or '').strip() or None


def _hevy_custom(tags):
    """A Hevy set's tags back as its custom text ('failure, RPE 9.5'), the way hevy_import.py wrote it."""
    return ', '.join(f'RPE {tags[k]}' if k == 'rpe' else str(tags[k])
                     for k in ('type', 'distance', 'rpe', 'hevy') if k in tags)


def _doc_set(lbs, reps, seconds, tags, key, done):
    n = reps if reps is not None else seconds
    out = {'lbs': '' if lbs is None else training._json(lbs), 'reps': '' if n is None else training._json(n),
           'done': bool(done)}
    custom = tags.get(key or 'custom') or _hevy_custom(tags)  # a value typed with no custom column is 'custom'
    if custom not in (None, ''):
        out['custom'] = custom
    return out


def _doc_exercise(x, plan):
    """An exercise row as the doc has it: in the plan (planned sets, never done) or in the log (what was logged).
    id: its row id, what the coach's tools take."""
    key = x['tag_keys'][0] if x['tag_keys'] else None
    out = {'exId': x['ex_key'], 'id': x['id'], 'name': x['typed_name']}
    out.update({k: v for k, v in (('timed', x['timed']), ('cue', x['cue']), ('custom_name', key)) if v})
    if x.get('rest_seconds') is not None:
        out['rest_seconds'] = x['rest_seconds']
    if plan:
        out['sets'] = [_doc_set(s['planned_lbs'], s['planned_reps'], s['planned_seconds'], s['planned_tags'], key, False)
                       for s in x['sets'] if s['planned']]
        return out
    out.update({k: v for k, v in (('note', x['note']), ('media', x['media']), ('removed', x['status'] == 'removed'))
                if v})
    sets = list(x['sets'])
    while sets and not sets[-1]['planned'] and not _logged(sets[-1]):  # cleared by the tracker (save_log)
        sets.pop()
    out['sets'] = [_doc_set(s['lbs'], s['reps'], s['seconds'], s['tags'], key, s['done']) for s in sets]
    return out


def _doc(w):
    xs = [int(x['ex_key'][1:]) for x in w['exercises'] if re.fullmatch(r'x\d+', x['ex_key'] or '')]
    doc = {'id': w['doc_id'], 'workoutId': w['id'], 'name': w['name'], 'status': w['status'], 'source': w['source'],
           'assignedFor': w['date'] and w['date'].isoformat(), 'rating': w['rating'], 'note': w['note'],
           **{k: w[c] and _iso(w[c]) for k, c in (('createdAt', 'created_at'), ('startedAt', 'started_at'),
                                                   ('updatedAt', 'updated_at'), ('finishedAt', 'finished_at'))},
           'exercises': [_doc_exercise(x, True) for x in w['exercises']
                         if x['origin'] != 'user' and x['status'] == 'active'],
           'log': [] if w['status'] == 'planned' else [_doc_exercise(x, False) for x in w['exercises']
                                                       if x['status'] == 'active' or
                                                       (x['status'] == 'removed' and any(map(_logged, x['sets'])))],
           'nextExId': max(xs, default=0) + 1, 'changes': w['changes'], 'logBase': w['log_base']}
    return {k: v for k, v in doc.items() if v not in (None, '', 0) or k in ('exercises', 'log')}


def when(w):
    """What to sort a doc by: when it was finished, else last logged, else the date it's for."""
    return w.get('finishedAt') or w.get('updatedAt') or w.get('assignedFor') or ''


def workouts(conn, uid, status=None):
    """The user's workouts as docs ([{docId, ...doc}]), newest first; only one status if given."""
    docs = [{'docId': w['doc_id'], **_doc(w)} for w in _load(conn, uid)]
    return sorted([w for w in docs if not status or w.get('status') == status], key=when, reverse=True)


# ---- the tracker's writes (#241, wilo/tracker_api.py) -----------------------------
# The tracker reads the docs above (tracker_workouts) and writes back what it owns: the log, the status, the rating
# (save_log). Its log becomes rows: exercises match by exId, sets by position. Every
# change is the user's (by 'user', source 'tracker') through training.write(), so it lands in training.edits.
# Every query is filtered by uid.

TRACKER = training.Who('user', 'tracker')


def tracker_workouts(conn, uid):
    """Every workout of the user as [{docId, ...doc}], in three queries."""
    return [{'docId': w['doc_id'], **_doc(w)} for w in _load(conn, uid)]


def _value(v):
    """A set's weight or reps from the tracker: a number, or None for blank."""
    if isinstance(v, bool) or v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return v if isinstance(v, (int, float)) else float(v)
    except ValueError:
        return None


def _instant(v):
    try:
        return datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except ValueError:
        return None


def save_log(conn, uid, doc_id, body, now):
    """The tracker's save. body: {status?, log?, rating?, finishedAt?, name?, assignedFor?, baseUpdatedAt?}. A doc id
    the user doesn't have yet is a workout logged with no plan: it is made (it needs a log; name, and assignedFor as
    YYYY-MM-DD). The log is the tracker's whole list: exercises by exId (an exId the workout doesn't have is one the
    user added), sets by position; sets past the log's are cleared, and an exercise the user added and then took out
    is marked removed. The plan's columns are never touched. One transaction.
    baseUpdatedAt (#302): the updatedAt of the copy the client built this save on. If the workout changed since (the
    web, the phone, the coach), nothing is written and the answer is 'stale' with the server's copy: a stale draft
    never overwrites newer data. Without it the save goes through, so older app builds keep working.
    Returns {'ok': True, 'updatedAt'} or {'ok': False, 'error': ..., 'workout'?}."""
    status, log = body.get('status'), body.get('log')
    if status is not None and status not in STATUSES:
        return {'ok': False, 'error': f'status: one of {", ".join(STATUSES)}'}
    if log is not None and not (isinstance(log, list) and all(isinstance(x, dict) for x in log)):
        return {'ok': False, 'error': 'log: a list of exercises'}
    with conn.transaction():
        found = _rows(conn, 'SELECT id, source, status, started_at, finished_at, updated_at FROM training.workouts '
                            'WHERE uid = %s AND doc_id = %s FOR UPDATE', [uid, doc_id])
        if not found and log is None:
            return {'ok': False, 'error': 'not found'}
        if found and _stale(found[0]['updated_at'], body.get('baseUpdatedAt')):
            return {'ok': False, 'error': 'stale',
                    'workout': {'docId': doc_id, **_doc(_load(conn, uid, doc_id=doc_id)[0])}}
        w = found[0] if found else {
            'id': training.write(conn, TRACKER, 'workout', uid=uid, doc_id=doc_id, name=str(body.get('name') or 'Workout'),
                                 date=_day(body.get('assignedFor') or _iso(now)), status='in progress', source='wilo',
                                 created_at=now),
            'source': 'wilo', 'status': 'planned', 'started_at': None, 'finished_at': None}
        fields = {'updated_at': now}
        if status:
            fields['status'] = status
        # Started now only when a planned workout starts: editing an old done one (a note) keeps its times.
        if status in ('in progress', 'done') and w['status'] == 'planned' and not w['started_at']:
            fields['started_at'] = now
        if status == 'done' and not w['finished_at']:  # once finished, it keeps the time it was finished
            fields['finished_at'] = _instant(body.get('finishedAt')) or now
        if 'rating' in body:
            fields['rating'] = str(body['rating'])[:20] if body['rating'] else None
        training.write(conn, TRACKER, 'workout', w['id'], **fields)
        if log is not None:
            _pg_save_log(conn, w['id'], log, w['source'] == 'hevy')
    return {'ok': True, 'updatedAt': _iso(now)}


def move(conn, uid, doc_id, day):
    """The user moves a planned workout to `day` (YYYY-MM-DD, their calendar day), as change does for the coach. Only
    a planned one: sets logged belong to the day they were done. Other workouts on that day are left alone: a day can
    hold several. updated_at stays, as when the coach moves one, so an open draft of it doesn't turn stale.
    Returns {'ok': True, 'assignedFor'} or {'ok': False, 'error': 'bad day' / 'not found' / 'not planned', 'status'?}."""
    try:
        to = datetime.strptime(day, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return {'ok': False, 'error': 'bad day'}
    with conn.transaction():
        found = _rows(conn, 'SELECT id, status FROM training.workouts WHERE uid = %s AND doc_id = %s FOR UPDATE',
                      [uid, doc_id])
        if not found:
            return {'ok': False, 'error': 'not found'}
        if found[0]['status'] != 'planned':
            return {'ok': False, 'error': 'not planned', 'status': found[0]['status']}
        training.write(conn, TRACKER, 'workout', found[0]['id'], date=to)
    return {'ok': True, 'assignedFor': to.isoformat()}


def _stale(updated_at, base):
    """Whether the workout changed after base, the updatedAt the client loaded (as _iso gives it, to the ms).
    No base (an older client) or a row never saved: not stale."""
    if base is None or updated_at is None:
        return False
    b = _instant(base)
    if b is None or b.tzinfo is None:
        return True  # a base we can't read can't prove the copy is current
    return updated_at.replace(microsecond=updated_at.microsecond // 1000 * 1000) > b


def _pg_save_log(conn, wid, log, hevy):
    rows = {x['ex_key']: x for x in _rows(
        conn, 'SELECT id, ex_key, origin, status, timed FROM training.workout_exercises WHERE workout_id = %s', [wid])}
    seen = set()
    for i, x in enumerate(log):
        k = x.get('exId')
        if not isinstance(k, str) or k in seen:
            continue
        seen.add(k)
        key = _tag_key(x)
        f = {'position': i, 'typed_name': str(x.get('name') or ''), 'note': x.get('note') or None,
             'media': x.get('media') or None, 'tag_keys': [key] if key else []}
        r = rows.get(k)
        if r is None:
            timed = bool(x.get('timed'))
            ex_id = training.write(conn, TRACKER, 'workout_exercise', workout_id=wid, ex_key=k, origin='user',
                                   timed=timed, status='removed' if x.get('removed') else 'active', **f)
        else:
            timed = r['timed'] if r['origin'] != 'user' else bool(x.get('timed'))  # the plan's timed wins (#85)
            if x.get('removed') and r['status'] == 'active':
                f['status'] = 'removed'
            ex_id = training.write(conn, TRACKER, 'workout_exercise', r['id'], **f)
        _pg_save_sets(conn, ex_id, [s for s in x.get('sets') or [] if isinstance(s, dict)], timed, key, hevy)
    for k, r in rows.items():  # one the user added, then took out (the tracker drops it from its list)
        if k not in seen and r['origin'] == 'user' and r['status'] == 'active':
            training.write(conn, TRACKER, 'workout_exercise', r['id'], status='removed')


def _pg_save_sets(conn, ex_id, sets, timed, key, hevy):
    rows = _rows(conn, 'SELECT id, lbs, reps, seconds, tags FROM training.sets WHERE workout_exercise_id = %s '
                       'ORDER BY position, id', [ex_id])
    for i, s in enumerate(sets):
        n = _value(s.get('reps'))
        f = {'lbs': _value(s.get('lbs')), 'reps': None if timed else n, 'seconds': n if timed else None,
             'done': bool(s.get('done'))}
        custom = '' if s.get('custom') is None else str(s['custom'])
        tags = {key or 'custom': custom} if custom.strip() and not hevy else {}
        if i < len(rows):
            r = rows[i]
            shown = _doc_set(r['lbs'], r['reps'], r['seconds'], r['tags'], key, False).get('custom', '')
            if not hevy and custom != str(shown):  # unchanged text keeps its tags (a Hevy set's are split up)
                f['tags'] = tags
            training.write(conn, TRACKER, 'set', r['id'], **f)
        else:
            training.write(conn, TRACKER, 'set', workout_exercise_id=ex_id, position=i, tags=tags, **f)
    for r in rows[len(sets):]:
        training.write(conn, TRACKER, 'set', r['id'], lbs=None, reps=None, seconds=None, tags={}, done=False)


# Every Postgres table with a uid column: what delete_account removes. Workouts take their exercises, sets and edits
# with them, and app.users its coach profile (ON DELETE CASCADE).
ACCOUNT_TABLES = ('training.workouts', 'training.lift_names', 'traces.tool_calls', 'traces.llm_calls',
                  'traces.feedback', 'traces.turns', 'traces.threads', 'app.subscriptions', 'app.users')


def delete_account(conn, uid):
    """Delete everything stored for this user on Postgres, in one transaction (App Store: deleting an account from
    the app deletes its data). The owner's account can't be: CONFIG['uid'] is the coach's own training history."""
    if uid == CONFIG['uid']:
        raise PermissionError("the owner's account can't be deleted from the app")
    with conn.transaction():
        for table in ACCOUNT_TABLES:
            conn.execute(f'DELETE FROM {table} WHERE uid = %s', [uid])


def delete_account_firestore(db, uid):
    """The same on Firestore: users/{uid} with everything under it (days, events, todos), and the chat docs kept
    from before Postgres (threads, spend, daily usage: the 2026-12-08 backup)."""
    if uid == CONFIG['uid']:
        raise PermissionError("the owner's account can't be deleted from the app")
    db.recursive_delete(db.collection('users').document(uid))
    for snap in db.collection('chat_threads').where('uid', '==', uid).stream():
        db.recursive_delete(snap.reference)
    db.collection('chat_spend').document(uid).delete()
    for snap in db.collection('chat_usage').where('uid', '==', uid).stream():
        snap.reference.delete()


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


def _field(e):
    """' [Side]' when the exercise has a custom column, so the next plan can carry it over (#232)."""
    return f' [{_tag_key(e)}]' if _tag_key(e) else ''


def _done_line(e, timed):
    done = [s for s in e.get('sets', []) if s.get('done')]
    return f'{e["name"].strip()}{_field(e)} {_sets(done, timed)}{_note(e)}{_media(e)}' if done else None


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
    """The workout the user is on, as text: the one in progress, else today's plan. One line per exercise: its id,
    name, the plan as it is now and the sets logged so far. Exercises the user added are marked."""
    ws = workouts(db, uid)
    w = next((x for x in ws if x.get('status') == 'in progress'), None) or next(
        (x for x in ws if x.get('status') == 'planned' and str(x.get('assignedFor') or '')[:10] == today), None)
    if not w:
        nxt = min((x for x in ws if x.get('status') == 'planned' and str(x.get('assignedFor') or '')[:10] > today),
                  key=lambda x: str(x.get('assignedFor')), default=None)
        return f'nothing in progress or planned for {today}' + (
            f'; next planned: {str(nxt["assignedFor"])[:10]} {nxt["name"]} (workout {nxt["workoutId"]})' if nxt else '')
    log = {e.get('exId'): e for e in w.get('log', [])}
    lines = [f'{w["name"]} (workout {w["workoutId"]}, {str(w.get("assignedFor") or "")[:10]}, {w.get("status")})']
    for e in w.get('exercises', []):
        timed = e.get('timed')
        mine = log.pop(e.get('exId'), None)
        name = (mine or e)['name'].strip()
        line = f'{e["id"]} {name}{_field(mine or e)}: plan {_sets(e.get("sets", []), timed)}'
        if mine and mine.get('removed'):
            line += ' | removed by the user'
        elif mine:
            done = [s for s in mine.get('sets', []) if s.get('done')]
            line += f' | done {_sets(done, timed) if done else "none"}{_note(mine)}'
        lines.append(line)
    for e in log.values():   # what's left: exercises the user added in the tracker
        if not e.get('removed'):
            done = [s for s in e.get('sets', []) if s.get('done')]
            lines.append(f'{e["id"]} {e["name"].strip()}{_field(e)} (added by the user): done '
                         f'{_sets(done, e.get("timed")) if done else "none"}{_note(e)}')
    return '\n'.join(lines)


def _logged_docs(db, uid):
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



def history(conn, uid, query, limit):
    """What was logged on exercises whose name matches, newest first: one entry per exercise, with its workout and
    its sets' logged columns."""
    out = []
    for w in sorted((w for w in _load(conn, uid) if w['status'] != 'planned'), key=_when, reverse=True):
        for x in w['exercises']:
            if x['status'] == 'active' and name_matches(query, x['typed_name']):
                e = _shown_exercise(x, ('id',) + DONE_COLUMNS)
                out.append({**_trim({'workout_id': w['id'], 'workout': w['name'], 'date': w['date'], 'status': w['status'],
                                     'finished_at': w['finished_at'] and _iso(w['finished_at'])}),
                            'exercise_id': e.pop('id'), **e})
    return out[:limit]


def names(db, uid):
    """Every distinct exercise name the user has logged, with how often and when it was last done."""
    seen = {}
    for w in _logged_docs(db, uid):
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


def profile(db, uid):
    """The user's coaching profile. A new user has none yet: empty sections, exists=False."""
    rows = _rows(db, 'SELECT * FROM app.coach_profiles WHERE uid = %s', [uid])  # a section not there yet is NULL
    doc = {k: v for k, v in (rows[0] if rows else {}).items() if v is not None}
    exists, doc['updatedAt'] = bool(rows), doc.get('updated_at') and _iso(doc['updated_at'])
    return {'exists': exists, 'profile': {k: doc.get(k, '') for k in PROFILE_SECTIONS},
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
    with db.transaction():  # the profile hangs off app.users, which has no row yet for a user who never synced
        db.execute('INSERT INTO app.users (uid) VALUES (%s) ON CONFLICT DO NOTHING', [uid])
        db.execute('INSERT INTO app.coach_profiles (uid, preferences, limitations, plan, notes, updated_at) '
                   'VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (uid) DO UPDATE SET preferences = '
                   'EXCLUDED.preferences, limitations = EXCLUDED.limitations, plan = EXCLUDED.plan, '
                   'notes = EXCLUDED.notes, updated_at = EXCLUDED.updated_at',
                   [uid, *(doc[k] or None for k in PROFILE_SECTIONS), now])
    return {'ok': True, 'path': path, 'changes': changes}


# ---- personal records (#236) -------------------------------------------------
# A set is a PR unless an earlier set of the same exercise was at least as heavy AND at least as many reps
# (Thom's rule: best 20x10, then 20x11 and 25x10 are PRs, 20x9 isn't). Bodyweight (0 lbs) and timed (reps are
# seconds) work the same way. Per exercise, only the sets nothing beats: records_from_history builds them from the
# sets for the tracker's Finish card (/tracker/records), which folds the workout on screen in with the same rule
# (fe/index.html mergeRecords). Left and right are tracked separately (a custom value of l / left / r / right);
# other custom values are ignored (real data: "r 15 s" vs "r 15s", "puah"). Typos skipped: a weighted set of over
# 100 reps ("45x703"). training.records is the same rule as a view, with variations split out.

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


def records_from_history(db, uid, exclude=None):
    """The records from every logged workout but `exclude` (a doc id), oldest first: what the tracker's Finish card
    compares against (wilo/tracker_api.py), leaving out the workout on screen, since its sets are already saved as
    you go. Same rule as training.records, without the variations."""
    records = {}
    for w in sorted((w for w in _logged_docs(db, uid) if w['docId'] != exclude), key=when):
        records, _ = merge_records(records, w['log'])
    return records


FLASHBACK_DAYS = 14   # the latest workout at least two weeks old: 28 found nothing for users a month in (Kaia)
FLASHBACK_MAX = 2


def _done_sets(log):
    """{record_key: (name, timed, [(lbs, reps), ...])}: each exercise's done sets (seconds when timed), left and right
    apart. Same filter as merge_records."""
    out = {}
    for ex in log:
        if ex.get('removed'):
            continue
        for s in ex.get('sets') or []:
            reps, lbs = _num(s.get('reps')), _num(s.get('lbs'))
            if not s.get('done') or reps <= 0 or (lbs > 0 and reps > 100):
                continue
            custom = _side(s.get('custom')) if ex.get('custom_name') else ''
            k = record_key(ex.get('name'), custom)
            out.setdefault(k, (ex.get('name', '').strip(), bool(ex.get('timed')), []))[2].append((lbs, reps))
    return out


def flashback(db, uid, log, exclude, today):
    """The Finish card's flashback: "this was you then". For each exercise in `log` (the workout on screen, `exclude`
    its doc id), a set from the latest workout at least FLASHBACK_DAYS before `today` (a date) that a set today
    beats beyond argument: as heavy or heavier AND as many reps or more, one of them strictly (the PR rule). Of those
    pairs, the biggest weight gain, then reps. Up to FLASHBACK_MAX exercises, biggest gain first. Nothing when nothing
    went up: an inner critic sees through a stretch (fewer reps at more weight doesn't count)."""
    now = _done_sets(log)
    cutoff = (today - timedelta(days=FLASHBACK_DAYS)).isoformat()
    past = {}   # key -> (day, [(lbs, reps)]), from the latest workout at or before the cutoff
    for w in _logged_docs(db, uid):   # newest first
        day = str(w.get('finishedAt') or w.get('assignedFor') or '')[:10]
        if w['docId'] == exclude or not day or day > cutoff:
            continue
        for k, (_, _, pts) in _done_sets(w['log']).items():
            past.setdefault(k, (day, pts))
    out = []
    for k, (name, timed, pts) in now.items():
        if k not in past:
            continue
        day, then_pts = past[k]
        pairs = [(t, n) for t in then_pts for n in pts if n[0] >= t[0] and n[1] >= t[1] and n != t]
        if not pairs:
            continue
        # Then: the strongest set today beats (a warm-up from then would flatter); now: the biggest step past it.
        t, n = max(pairs, key=lambda p: (p[0], p[1][0] - p[0][0], p[1][1] - p[0][1]))
        gain = (n[0] - t[0]) / t[0] if t[0] else 0
        out.append({'name': name, 'custom': k.split('|', 1)[1], 'timed': timed,
                    'then': {'day': day, 'lbs': t[0], 'reps': t[1]}, 'now': {'lbs': n[0], 'reps': n[1]},
                    'gain': round(gain + (n[1] - t[1]) / max(t[1], 1) / 100, 4)})
    seen, best = set(), []
    for f in sorted(out, key=lambda f: -f['gain']):   # one line per exercise: left and right would fill both
        if f['name'].lower() not in seen:
            seen.add(f['name'].lower())
            best.append({**f, 'custom': ''})
    return best[:FLASHBACK_MAX]



def main(argv=None):
    p = argparse.ArgumentParser(description='Read WILO workouts.')
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('recent')
    r.add_argument('--status', choices=STATUSES)
    r.add_argument('--limit', type=int, default=5)
    sub.add_parser('get').add_argument('workout_id', type=int)
    h = sub.add_parser('history')
    h.add_argument('name', help='exercise name; loose match (case, spacing, punctuation, plurals, word order)')
    h.add_argument('--limit', type=int, default=5)
    sub.add_parser('names')
    args = p.parse_args(argv)

    db = connect_pg()
    uid = CONFIG['uid']  # the command line acts as the user in config
    if args.cmd == 'recent':
        out = recent(db, uid, args.status, args.limit)
    elif args.cmd == 'get':
        out = get(db, uid, args.workout_id)
    elif args.cmd == 'history':
        out = history(db, uid, args.name, args.limit)
    else:
        out = names(db, uid)

    print(json.dumps(out, indent=2, default=str))
    return 1 if isinstance(out, dict) and out.get('ok') is False else 0


if __name__ == '__main__':
    sys.exit(main())
