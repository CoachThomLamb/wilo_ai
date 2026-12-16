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

Postgres (#241): with WILO_DATABASE_URL set, the server hands these functions a Postgres connection
(connect_pg) instead of Firestore for workouts and the profile; days, events and todos stay on Firestore. The
functions take either and return the same shapes. On Postgres a workout is rows (migrations/001_training.sql):
reads build the same doc from them (the plan as it is now and the log; no original plan or diffs, the changes
are in training.edits), and writes go through wilo/training.py write(), so every change is logged.

Settings come from config/wilo.json, and the workout shape from
schema/workout.schema.json. Output is JSON on stdout.

    .venv/bin/python -m wilo.data recent [--status planned|"in progress"|done] [--limit N]
    .venv/bin/python -m wilo.data get <docId>
    .venv/bin/python -m wilo.data assign <file.json|-> [--write]
    .venv/bin/python -m wilo.data change <docId> <ops.json|-> [--write]
    .venv/bin/python -m wilo.data history <exercise name> [--limit N]
    .venv/bin/python -m wilo.data names
    .venv/bin/python -m wilo.data records [--all] [--write]

assign and change are dry runs unless --write is passed. GOOGLE_APPLICATION_CREDENTIALS,
if set, overrides the key path in the config. WILO_DATABASE_URL, if set, points them at Postgres (not records).
"""

import argparse
import copy
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from wilo import training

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


def connect():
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
    return pg.connect(url or os.environ['WILO_DATABASE_URL'])


def _pg(db):
    """True for a Postgres connection, False for Firestore."""
    return hasattr(db, 'execute')


def _rows(conn, query, args):
    from psycopg.rows import dict_row
    return conn.cursor(row_factory=dict_row).execute(query, args).fetchall()


def _day(value):
    """A workout's date (assignedFor) as a date, or None if it isn't one."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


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


def _loose_sets(sets):
    """Planned sets as Claude often sends them, made valid (#287): `done` left out (a planned set is never done), or
    a timed set given as `seconds` instead of `reps`. Anything else is left for validation to refuse."""
    if not isinstance(sets, list):
        return sets
    out = []
    for s in sets:
        if isinstance(s, dict):
            s = dict(s)
            if 'reps' not in s and 'seconds' in s:
                s['reps'] = s.pop('seconds')
            s.setdefault('done', False)
        out.append(s)
    return out


def _loose_exercise(x):
    return {**x, 'sets': _loose_sets(x['sets'])} if isinstance(x, dict) and 'sets' in x else x


def _loose_op(op):
    """One change op, forgiving the shapes Claude gets wrong first time (#287): {"workout": {"assignedFor": ...}}
    for {"op": "workout", "assignedFor": ...}, and loose sets in an added, replaced or set exercise."""
    if not isinstance(op, dict):
        return op
    if 'op' not in op and set(op) == {'workout'} and isinstance(op['workout'], dict):
        op = {'op': 'workout', **op['workout']}
    op = dict(op)
    if 'exercise' in op:
        op['exercise'] = _loose_exercise(op['exercise'])
    if op.get('op') == 'set' and isinstance(op.get('fields'), dict) and 'sets' in op['fields']:
        op['fields'] = {**op['fields'], 'sets': _loose_sets(op['fields']['sets'])}
    return op


def assign(db, uid, workout, write, now):
    """Plan a new workout: status planned, every exercise gets an exId. Dry run unless write."""
    if isinstance(workout, dict) and isinstance(workout.get('exercises'), list):
        workout = {**workout, 'exercises': [_loose_exercise(x) for x in workout['exercises']]}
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
    if _pg(db) and not _day(doc['assignedFor']):
        errors.append(f"assignedFor: {doc['assignedFor']!r} is not a YYYY-MM-DD date")
    if errors:
        return {'ok': False, 'errors': errors}
    out = {'docId': key, 'name': doc['name'], 'assignedFor': doc['assignedFor'], 'exercises': _outline(plan)}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, **out}
    # The ID is made from the minute and the name, so the same workout planned for several days at once (#287)
    # would clash: another day gets -2, and so on. The same workout for the same day again is a repeat: refused.
    for n in range(1, 10):
        k = key if n == 1 else f'{key}-{n}'
        path = f'users/{uid}/{WORKOUTS}/{k}'
        taken = _read(db, uid, k)
        if taken is not None:
            if str(taken.get('assignedFor') or '')[:10] == str(doc['assignedFor'])[:10]:
                return {'ok': False, 'errors': [f'{path} already exists']}
            continue
        if _pg(db):
            if not _pg_assign(db, uid, k, doc, now):
                return {'ok': False, 'errors': [f'{path} already exists']}
            return {'ok': True, 'path': path, **out, 'docId': k}
        ref = collection(db, uid, WORKOUTS).document(k)
        ref.set(doc)
        return {'ok': ref.get().to_dict() == doc, 'path': path, **out, 'docId': k}
    return {'ok': False, 'errors': [f'{path} already exists']}


def _read(db, uid, doc_id):
    """One workout doc, or None."""
    if _pg(db):
        return _pg_workouts(db, uid, doc_id).get(doc_id)
    snap = collection(db, uid, WORKOUTS).document(doc_id).get()
    return snap.to_dict() if snap.exists else None


def change(db, uid, doc_id, ops, write, now):
    """Add one diff (a list of ops) to a workout's plan. Returns the plan's outline as it would be / now is.
    Refuses a done workout: its plan is history. Never touches the log. Dry run unless write."""
    path = f'users/{uid}/{WORKOUTS}/{doc_id}'
    doc = _read(db, uid, doc_id)
    if doc is None:
        return {'ok': False, 'errors': [f'{path} not found']}
    if doc.get('status') == 'done':
        return {'ok': False, 'errors': [f'{path} is done; its plan is history until reopened (reopen_workout)']}
    if not ops:
        return {'ok': False, 'errors': ['no ops']}
    ops = [_loose_op(op) for op in ops]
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
    diff = {'at': _iso(now), 'ops': stored}
    # Postgres keeps the plan as it is now (its changes are in training.edits); Firestore replays every diff
    plan, diffs = (doc['exercises'], [diff]) if _pg(db) else (doc.get('plan', []), doc.get('diffs', []) + [diff])
    try:
        exercises, fields = apply_diffs(plan, diffs)
    except ValueError as e:
        return {'ok': False, 'errors': [str(e)]}
    update = {'diffs': diffs, 'exercises': exercises, 'nextExId': next_id, **fields}
    errors = validate({**doc, 'plan': plan, **update})
    if _pg(db) and 'assignedFor' in fields and not _day(fields['assignedFor']):
        errors.append(f"assignedFor: {fields['assignedFor']!r} is not a YYYY-MM-DD date")
    if errors:
        return {'ok': False, 'errors': errors}
    out = {'exercises': _outline(exercises), **fields}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, **out}
    if _pg(db):
        _pg_change(db, uid, doc_id, exercises, fields,
                   {o['exId']: o['exercise']['exId'] for o in stored if o['op'] == 'replace'})
    else:
        collection(db, uid, WORKOUTS).document(doc_id).update(update)  # only the plan's fields: the log stays
    return {'ok': True, 'path': path, **out}


def reopen(db, uid, doc_id, write, now):
    """A done workout back to in progress, the same as tapping Done ✓ in the tracker (#237, #250): its log,
    finishedAt and rating stay, and change works on it again. Dry run unless write."""
    path = f'users/{uid}/{WORKOUTS}/{doc_id}'
    doc = _read(db, uid, doc_id)
    if doc is None:
        return {'ok': False, 'errors': [f'{path} not found']}
    status = doc.get('status')
    if status != 'done':
        return {'ok': False, 'errors': [f'{path} is {status}, not done; nothing to reopen']}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, 'status': 'in progress'}
    if _pg(db):
        training.write(db, _coach('reopen_workout'), 'workout', _pg_id(db, uid, doc_id), status='in progress',
                       updated_at=now)
    else:
        collection(db, uid, WORKOUTS).document(doc_id).update({'status': 'in progress', 'updatedAt': _iso(now)})
    return {'ok': True, 'path': path, 'status': 'in progress'}


def delete_workout(db, uid, doc_id, write):
    """Delete a workout that holds no training: not done, and no set ticked in its log. A plan made by
    mistake can be made again; logged sets can't, so those workouts are refused. Returns the deleted doc
    (so the chat keeps a copy). Dry run unless write."""
    path = f'users/{uid}/{WORKOUTS}/{doc_id}'
    doc = _read(db, uid, doc_id)
    if doc is None:
        return {'ok': False, 'errors': [f'{path} not found']}
    if doc.get('status') == 'done':
        return {'ok': False, 'errors': [f'{path} is done; its training is history and is not deleted']}
    if any(s.get('done') for e in doc.get('log', []) if not e.get('removed') for s in e.get('sets', [])):
        return {'ok': False, 'errors': [f'{path} has logged sets; it is not deleted']}
    out = {'docId': doc_id, 'name': doc.get('name'), 'assignedFor': doc.get('assignedFor'), 'status': doc.get('status')}
    if not write:
        return {'ok': True, 'dryRun': True, 'path': path, **out}
    if _pg(db):  # its rows and edit lines go with it
        db.execute('DELETE FROM training.workouts WHERE uid = %s AND doc_id = %s', [uid, doc_id])
    else:
        collection(db, uid, WORKOUTS).document(doc_id).delete()
    return {'ok': True, 'path': path, 'deleted': {**out, **doc}}


# ---- workouts on Postgres (#241) ---------------------------------------------
# The same docs as Firestore's, built from training.workouts / workout_exercises / sets. The plan as it is now
# (exercises) is the plan's rows still active, with their planned sets; the log is every row the user could see
# (none for a planned workout), with what was logged. No plan as first written and no diffs: each change is in
# training.edits, and `changes` counts them. Writes are Wilo's (by 'wilo', source 'chat') through training.write().
# Every query is filtered by uid.

def _coach(reason):
    """Wilo's edits, linked to the chat turn behind them when the tracker's chat made them (training.CHAT_TURN)."""
    thread, turn = training.CHAT_TURN.get()
    return training.Who('wilo', 'chat', chat_thread_id=thread, chat_turn=turn, reason=reason)


def _pg_id(conn, uid, doc_id):
    row = conn.execute('SELECT id FROM training.workouts WHERE uid = %s AND doc_id = %s', [uid, doc_id]).fetchone()
    return row and row[0]


def _tag_key(x):
    return (x.get('custom_name') or '').strip() or None


def _rest(x):
    """An exercise's rest between sets, in whole seconds, or None."""
    r = x.get('rest_seconds')
    return None if r in (None, '') else int(r)


def _planned(s, timed, key):
    """A plan's set as a row's planned columns."""
    n = None if s.get('reps') in (None, '') else s['reps']
    return {'planned': True, 'planned_lbs': None if s.get('lbs') in (None, '') else s['lbs'],
            'planned_reps': None if timed else n, 'planned_seconds': n if timed else None,
            'planned_tags': {key: s['custom']} if key and s.get('custom') not in (None, '') else {}}


def _pg_add_exercise(conn, who, workout_id, x, position):
    key = _tag_key(x)
    ex_id = training.write(conn, who, 'workout_exercise', workout_id=workout_id, ex_key=x['exId'], position=position,
                           typed_name=x['name'], cue=x.get('cue') or None, timed=bool(x.get('timed')),
                           rest_seconds=_rest(x), tag_keys=[key] if key else [], origin='plan')
    for i, s in enumerate(x.get('sets', [])):
        training.write(conn, who, 'set', workout_exercise_id=ex_id, position=i, **_planned(s, x.get('timed'), key))
    return ex_id


def _pg_update_exercise(conn, who, ex_id, x, position):
    """Bring an exercise's row and its planned sets to x. Logged values are left as they are."""
    key = _tag_key(x)
    training.write(conn, who, 'workout_exercise', ex_id, position=position, typed_name=x['name'],
                   cue=x.get('cue') or None, timed=bool(x.get('timed')), rest_seconds=_rest(x),
                   tag_keys=[key] if key else [])
    rows = [r[0] for r in conn.execute(
        'SELECT id FROM training.sets WHERE workout_exercise_id = %s ORDER BY position, id', [ex_id])]
    sets = x.get('sets', [])
    for i, s in enumerate(sets):
        f = _planned(s, x.get('timed'), key)
        if i < len(rows):
            training.write(conn, who, 'set', rows[i], **f)
        else:
            training.write(conn, who, 'set', workout_exercise_id=ex_id, position=i, **f)
    for set_id in rows[len(sets):]:  # no longer planned; a logged value stays
        training.write(conn, who, 'set', set_id, planned=False, planned_lbs=None, planned_reps=None,
                       planned_seconds=None, planned_tags={})


def _pg_assign(conn, uid, key, doc, now):
    """Write a new workout's rows. False if the doc id is taken."""
    who = _coach('assign_workout')
    with conn.transaction():
        if _pg_id(conn, uid, key):
            return False
        wid = training.write(conn, who, 'workout', uid=uid, doc_id=key, name=doc['name'],
                             date=_day(doc['assignedFor']), status='planned', source='wilo', planned_by='wilo',
                             created_at=now)
        for i, x in enumerate(doc['plan']):
            _pg_add_exercise(conn, who, wid, x, i)
    return True


def _pg_change(conn, uid, doc_id, exercises, fields, replaced):
    """Bring a workout's plan rows to `exercises` (the plan after the change): new exIds get rows, ones gone from
    the plan become removed (or replaced, pointing at what replaced them). One transaction."""
    who = _coach('change_workout')
    with conn.transaction():
        wid = _pg_id(conn, uid, doc_id)
        w = {'name': fields['name']} if 'name' in fields else {}
        if 'assignedFor' in fields:
            w['date'] = _day(fields['assignedFor'])
        if w:
            training.write(conn, who, 'workout', wid, **w)
        rows = dict(conn.execute("SELECT ex_key, id FROM training.workout_exercises WHERE workout_id = %s "
                                 "AND origin <> 'user' AND status = 'active'", [wid]).fetchall())
        ids = {}
        for i, x in enumerate(exercises):
            if x['exId'] in rows:
                ids[x['exId']] = rows.pop(x['exId'])
                _pg_update_exercise(conn, who, ids[x['exId']], x, i)
            else:
                ids[x['exId']] = _pg_add_exercise(conn, who, wid, x, i)
        for k, ex_id in rows.items():
            new = ids.get(replaced.get(k))
            training.write(conn, who, 'workout_exercise', ex_id,
                           **({'status': 'replaced', 'replaced_by': new} if new else {'status': 'removed'}))


def _hevy_custom(tags):
    """A Hevy set's tags back as its custom text ('failure, RPE 9.5'), the way hevy_import.py wrote it."""
    return ', '.join(f'RPE {tags[k]}' if k == 'rpe' else str(tags[k])
                     for k in ('type', 'distance', 'rpe', 'hevy') if k in tags)


def _pg_set(lbs, reps, seconds, tags, key, done):
    n = reps if reps is not None else seconds
    out = {'lbs': '' if lbs is None else training._json(lbs), 'reps': '' if n is None else training._json(n),
           'done': bool(done)}
    custom = tags.get(key or 'custom') or _hevy_custom(tags)  # a value typed with no custom column is 'custom'
    if custom not in (None, ''):
        out['custom'] = custom
    return out


def _pg_exercise(x, sets, plan):
    """An exercise row as the doc has it: in the plan (planned sets, never done) or in the log (what was logged)."""
    key = x['tag_keys'][0] if x['tag_keys'] else None
    out = {'exId': x['ex_key'], 'name': x['typed_name']}
    out.update({k: v for k, v in (('timed', x['timed']), ('cue', x['cue']), ('custom_name', key)) if v})
    if x.get('rest_seconds') is not None:
        out['rest_seconds'] = x['rest_seconds']
    if plan:
        out['sets'] = [_pg_set(s['planned_lbs'], s['planned_reps'], s['planned_seconds'], s['planned_tags'], key, False)
                       for s in sets if s['planned']]
        return out
    out.update({k: v for k, v in (('note', x['note']), ('media', x['media']), ('removed', x['status'] == 'removed'))
                if v})
    sets = list(sets)
    while sets and not sets[-1]['planned'] and _empty(sets[-1]):  # cleared by the tracker (save_log)
        sets.pop()
    out['sets'] = [_pg_set(s['lbs'], s['reps'], s['seconds'], s['tags'], key, s['done']) for s in sets]
    return out


def _empty(s):
    return not s['done'] and s['lbs'] is None and s['reps'] is None and s['seconds'] is None and not s['tags']


def _has_log(sets):
    """Whether anything was logged in these set rows (a removed exercise with nothing logged stays out of the log)."""
    return any(s['done'] or any(s[c] is not None for c in ('lbs', 'reps', 'seconds')) for s in sets or [])


def _pg_workouts(conn, uid, doc_id=None):
    """{doc_id: doc} for the user's workouts (only doc_id's if given), in three queries whatever the count."""
    where, args = ('w.uid = %s', [uid]) if doc_id is None else ('w.uid = %s AND w.doc_id = %s', [uid, doc_id])
    # changes: the coach's changes to the plan. log_base: how many of them came before the tracker's last save, i.e.
    # what its log has merged in (Firestore's logBase), so the tracker merges only newer ones.
    coach = "(e.reason = 'change_workout' OR (e.source = 'import' AND e.by = 'wilo'))"
    ws = _rows(conn, f'SELECT w.*, (SELECT count(DISTINCT e.at) FROM training.edits e WHERE e.workout_id = w.id AND {coach}) '
                     f'AS changes, (SELECT count(DISTINCT e.at) FROM training.edits e WHERE e.workout_id = w.id AND {coach} '
                     "AND e.at <= (SELECT max(t.at) FROM training.edits t WHERE t.workout_id = w.id AND t.source = 'tracker')) "
                     f'AS log_base FROM training.workouts w WHERE {where}', args)
    exs, sets = {}, {}
    for x in _rows(conn, 'SELECT we.* FROM training.workout_exercises we JOIN training.workouts w '
                         f'ON w.id = we.workout_id WHERE {where} ORDER BY we.position, we.id', args):
        exs.setdefault(x['workout_id'], []).append(x)
    for s in _rows(conn, 'SELECT s.* FROM training.sets s JOIN training.workout_exercises we ON we.id = '
                         's.workout_exercise_id JOIN training.workouts w ON w.id = we.workout_id '
                         f'WHERE {where} ORDER BY s.position, s.id', args):
        sets.setdefault(s['workout_exercise_id'], []).append(s)
    out = {}
    for w in ws:
        rows = exs.get(w['id'], [])
        xs = [int(x['ex_key'][1:]) for x in rows if re.fullmatch(r'x\d+', x['ex_key'] or '')]
        doc = {'id': w['doc_id'], 'name': w['name'], 'status': w['status'], 'source': w['source'],
               'assignedFor': w['date'] and w['date'].isoformat(), 'rating': w['rating'], 'note': w['note'],
               **{k: w[c] and _iso(w[c]) for k, c in (('createdAt', 'created_at'), ('startedAt', 'started_at'),
                                                       ('updatedAt', 'updated_at'), ('finishedAt', 'finished_at'))},
               'exercises': [_pg_exercise(x, sets.get(x['id'], []), True) for x in rows
                             if x['origin'] != 'user' and x['status'] == 'active'],
               'log': [] if w['status'] == 'planned' else [_pg_exercise(x, sets.get(x['id'], []), False)
                                                           for x in rows if x['status'] == 'active' or
                                                           (x['status'] == 'removed' and _has_log(sets.get(x['id'])))],
               'nextExId': max(xs, default=0) + 1, 'changes': w['changes'], 'logBase': w['log_base']}
        out[w['doc_id']] = {k: v for k, v in doc.items() if v not in (None, '', 0) or k in ('exercises', 'log')}
    return out


# ---- the tracker on Postgres (#241, wilo/tracker_api.py) --------------------------
# The tracker reads the same workout docs the coach's tools read (tracker_workouts) and writes back what it owns:
# the log, the status, the rating (save_log). Its log becomes rows: exercises match by exId, sets by position. Every
# change is the user's (by 'user', source 'tracker') through training.write(), so it lands in training.edits.
# Every query is filtered by uid.

TRACKER = training.Who('user', 'tracker')


def tracker_workouts(conn, uid):
    """Every workout of the user as [{docId, ...doc}], in three queries."""
    return [{'docId': k, **d} for k, d in _pg_workouts(conn, uid).items()]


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
    """The tracker's save. body: {status?, log?, rating?, finishedAt?, name?, assignedFor?}. A doc id the user doesn't
    have yet is a workout logged with no plan: it is made (it needs a log; name, and assignedFor as YYYY-MM-DD). The
    log is the tracker's whole list: exercises by exId (an exId the workout doesn't have is one the user added), sets
    by position; sets past the log's are cleared, and an exercise the user added and then took out is marked removed.
    The plan's columns are never touched. One transaction. Returns {'ok': True} or {'ok': False, 'error': ...}."""
    status, log = body.get('status'), body.get('log')
    if status is not None and status not in STATUSES:
        return {'ok': False, 'error': f'status: one of {", ".join(STATUSES)}'}
    if log is not None and not (isinstance(log, list) and all(isinstance(x, dict) for x in log)):
        return {'ok': False, 'error': 'log: a list of exercises'}
    with conn.transaction():
        found = _rows(conn, 'SELECT id, source, status, started_at, finished_at FROM training.workouts '
                            'WHERE uid = %s AND doc_id = %s', [uid, doc_id])
        if not found and log is None:
            return {'ok': False, 'error': 'not found'}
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
    return {'ok': True}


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
            shown = _pg_set(r['lbs'], r['reps'], r['seconds'], r['tags'], key, False).get('custom', '')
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
                  'traces.feedback', 'traces.turns', 'traces.threads', 'app.users')


def delete_account(conn, uid):
    """Delete everything stored for this user on Postgres, in one transaction (App Store: deleting an account from
    the app deletes its data). The owner's account can't be: CONFIG['uid'] is the coach's own training history."""
    if uid == CONFIG['uid']:
        raise PermissionError("the owner's account can't be deleted from the app")
    with conn.transaction():
        for table in ACCOUNT_TABLES:
            conn.execute(f'DELETE FROM {table} WHERE uid = %s', [uid])


def delete_account_firestore(db, uid):
    """The same on Firestore: users/{uid} with everything under it (todos, days, events, coach profile), the chat
    threads, spend and daily usage."""
    if uid == CONFIG['uid']:
        raise PermissionError("the owner's account can't be deleted from the app")
    db.recursive_delete(db.collection('users').document(uid))
    for snap in db.collection('chat_threads').where('uid', '==', uid).stream():
        db.recursive_delete(snap.reference)
    db.collection('chat_spend').document(uid).delete()
    for snap in db.collection('chat_usage').where('uid', '==', uid).stream():
        snap.reference.delete()


# ---- reading ---------------------------------------------------------------

def when(w):
    """What to sort a workout by: when it was finished, else last logged, else the date it's for."""
    return w.get('finishedAt') or w.get('updatedAt') or w.get('assignedFor') or ''


def workouts(db, uid, status=None):
    """The user's whole workout docs, newest first; only one status if given."""
    if _pg(db):
        docs = [{'docId': k, **d} for k, d in _pg_workouts(db, uid).items()]
    else:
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
    if changes := len(w.get('diffs') or []) or w.get('changes'):  # on Postgres, counted from training.edits
        out['changes'] = changes
    return out


def recent(db, uid, status, limit):
    """Workouts for the coach, at most MAX_LIST. Planned: earliest day first, so today's is first (#138: newest
    first hid today behind a week of later plans). Otherwise newest first."""
    rows = workouts(db, uid, status)
    if status == 'planned':
        rows.sort(key=lambda w: (str(w.get('assignedFor') or '')[:10], w['docId']))
    return [view(w) for w in rows[:min(limit, MAX_LIST)]]


def get(db, uid, doc_id):
    doc = _read(db, uid, doc_id)
    return {'docId': doc_id, **doc} if doc is not None else {'ok': False, 'errors': ['not found']}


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
    if _pg(db):  # app.coach_profiles: a section the user doesn't have is NULL
        rows = _rows(db, 'SELECT * FROM app.coach_profiles WHERE uid = %s', [uid])
        doc = {k: v for k, v in (rows[0] if rows else {}).items() if v is not None}
        exists, doc['updatedAt'] = bool(rows), doc.get('updated_at') and _iso(doc['updated_at'])
    else:
        snap = _profile_ref(db, uid).get()
        exists, doc = snap.exists, snap.to_dict() if snap.exists else {}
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
    if _pg(db):
        with db.transaction():  # the profile hangs off app.users, which has no row yet for a user who never synced
            db.execute('INSERT INTO app.users (uid) VALUES (%s) ON CONFLICT DO NOTHING', [uid])
            db.execute('INSERT INTO app.coach_profiles (uid, preferences, limitations, plan, notes, updated_at) '
                       'VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (uid) DO UPDATE SET preferences = '
                       'EXCLUDED.preferences, limitations = EXCLUDED.limitations, plan = EXCLUDED.plan, '
                       'notes = EXCLUDED.notes, updated_at = EXCLUDED.updated_at',
                       [uid, *(doc[k] or None for k in PROFILE_SECTIONS), now])
        return {'ok': True, 'path': path, 'changes': changes}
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


def records_from_history(db, uid, exclude=None):
    """The records doc built from every logged workout but `exclude` (a doc id), oldest first (one read per workout
    doc). On Postgres it is what the tracker's Finish card compares against (wilo/tracker_api.py), leaving out the
    workout on screen: its sets are already saved as you go. Same rule as training.records, without the variations."""
    records = {}
    for w in sorted((w for w in _logged(db, uid) if w['docId'] != exclude), key=when):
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
    for w in _logged(db, uid):   # newest first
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


def backfill_records(db, uids, write, now):
    """Build users/{uid}/coach/records for each uid. A dry run (counts only) unless write is True."""
    out = []
    for uid in uids:
        records = records_from_history(db, uid)
        if write and records:
            collection(db, uid, 'coach').document('records').set({'exercises': records, 'updatedAt': _iso(now)})
        out.append({'uid': uid, 'exercises': len(records), 'sets': sum(len(v) for v in records.values())})
    return {'ok': True, 'dryRun': not write, 'users': out}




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
    args = p.parse_args(argv)

    pg_url = os.environ.get('WILO_DATABASE_URL') if args.cmd != 'records' else None  # records: Firestore's doc
    db = connect_pg(pg_url) if pg_url else connect()
    uid, now = CONFIG['uid'], datetime.now(timezone.utc)  # the command line acts as the user in config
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
