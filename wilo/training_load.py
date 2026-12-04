"""
The loader (#241): rebuild the training tables (migrations/002_training.sql) from the JSONB copy of Firestore's
workout docs (public.workouts), then check the counts. Reads only Postgres, never Firestore.

    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.training_load

Re-running it rebuilds training.workouts / workout_exercises / sets / edits from scratch (lifts, lift groups and
lift names are kept). It prints counts only, never names or uids, and rolls back if a count doesn't match.

A doc holds the plan as first written (plan), the coach's changes to it (diffs), the plan as it is now
(exercises) and the tracker's own list with what was logged (log). Exercises are matched by exId across all
four. The log's order is what the user saw, so it sets the position; planned and logged sets line up by
position (the tracker copies the plan's sets into the log); the plan's `timed` wins (#85).
"""

import copy
import os
import re
import sys
from collections import Counter
from datetime import date

from wilo.training import _param

HEVY_TYPES = {'warmup', 'failure', 'dropset'}
DROPPED = ('fallback', 'original', 'swapped', 'target')  # tracker swap leftovers and the old target field
WORKOUT_KEYS = {'id', 'name', 'status', 'assignedFor', 'createdAt', 'startedAt', 'updatedAt', 'finishedAt', 'rating',
                'note', 'source', 'plan', 'diffs', 'exercises', 'log', 'logBase', 'nextExId'}
TRAINING_TABLES = ('edits', 'sets', 'workout_exercises', 'workouts')  # rebuilt; lifts are kept
WHAT = ('workouts', 'exercises', 'sets', 'done sets')


def _num(value, issues, what):
    """A set's weight / reps / seconds: a number, or None for blank. Anything else is counted and left out."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        issues[f'{what}: not a number'] += 1
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        issues[f'{what}: not a number'] += 1
        return None


def hevy_tags(custom):
    """Hevy's custom column (hevy_import.py joins set type, distance and RPE): 'failure, RPE 10' -> tags."""
    tags = {}
    for part in (p.strip() for p in custom.split(',')):
        if not part:
            continue
        if part in HEVY_TYPES:
            tags['type'] = part
        elif m := re.fullmatch(r'RPE ([\d.]+)', part):
            tags['rpe'] = m.group(1)
        elif re.fullmatch(r'[\d.]+ (km|mi)', part):
            tags['distance'] = part
        else:
            tags['hevy'] = part
    return tags


def _tags(s, key, hevy):
    custom = s.get('custom')
    if custom is None or (isinstance(custom, str) and not custom.strip()):
        return {}
    custom = str(custom)
    return hevy_tags(custom) if hevy else {key or 'custom': custom}


def _when(value):
    return value if isinstance(value, str) and value.strip() else None


def _day(value, issues):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        issues['workout date: not a date'] += 1
        return None


def _replay(doc, issues):
    """Walk the diffs over the plan, op by op. Returns (every exercise ever planned {exId: last version}, which
    were replaced {old exId: new exId}, edit lines). Each line: (at, target, field, old, new) with target
    ('workout', None) or ('workout_exercise', exId)."""
    current = copy.deepcopy(doc.get('plan') or [])
    seen = {x['exId']: x for x in current if x.get('exId')}
    replaced, lines = {}, []

    def find(ex_id):
        for i, x in enumerate(current):
            if x.get('exId') == ex_id:
                return i
        raise ValueError(ex_id)

    for d in doc.get('diffs') or []:
        at = d.get('at')
        for op in d.get('ops') or []:
            kind = op.get('op')
            try:
                if kind == 'add':
                    x = copy.deepcopy(op['exercise'])
                    current.insert(op.get('at', len(current)), x)
                    seen[x['exId']] = x
                    lines.append((at, ('workout_exercise', x['exId']), 'created', None, x))
                elif kind == 'remove':
                    current.pop(find(op['exId']))
                    lines.append((at, ('workout_exercise', op['exId']), 'status', 'active', 'removed'))
                elif kind == 'replace':
                    x = copy.deepcopy(op['exercise'])
                    current[find(op['exId'])] = x
                    seen[x['exId']] = x
                    replaced[op['exId']] = x['exId']
                    lines.append((at, ('workout_exercise', x['exId']), 'created', None, x))
                    lines.append((at, ('workout_exercise', op['exId']), 'status', 'active', 'replaced'))
                elif kind == 'move':
                    i = find(op['exId'])
                    current.insert(op['to'], current.pop(i))
                    lines.append((at, ('workout_exercise', op['exId']), 'position', i, op['to']))
                elif kind == 'set':
                    x = current[find(op['exId'])]
                    for f, v in op['fields'].items():
                        col = {'name': 'typed_name', 'custom_name': 'tag_keys', 'sets': 'planned_sets'}.get(f, f)
                        lines.append((at, ('workout_exercise', op['exId']), col, x.get(f), v))
                        x[f] = copy.deepcopy(v)
                elif kind == 'workout':
                    for f, col in (('name', 'name'), ('assignedFor', 'date')):
                        if f in op:
                            lines.append((at, ('workout', None), col, None, op[f]))
                else:
                    issues['plan change: unknown kind'] += 1
            except (KeyError, ValueError, IndexError, TypeError):
                issues['plan change: did not apply'] += 1
    if [x.get('exId') for x in current] != [x.get('exId') for x in doc.get('exercises') or []]:
        issues['plan changes replayed != stored plan (stored plan used)'] += 1
    return seen, replaced, lines


def _status(k, plan, seen, replaced, logged):
    l = logged.get(k)
    if k in plan or k not in seen:  # in the plan as it is now, or added by the user
        return 'removed' if l and l.get('removed') else 'active'
    return 'replaced' if k in replaced else 'removed'  # taken out of the plan by a change


def _sets(planned, logged, timed, key, hevy, issues):
    out = []
    for i in range(max(len(planned), len(logged))):
        row = {'position': i, 'planned_lbs': None, 'planned_reps': None, 'planned_seconds': None, 'planned_tags': {},
               'lbs': None, 'reps': None, 'seconds': None, 'tags': {}, 'done': False}
        if i < len(planned):
            ps = planned[i]
            n = _num(ps.get('reps'), issues, 'planned reps')
            row.update(planned_lbs=_num(ps.get('lbs'), issues, 'planned lbs'), planned_tags=_tags(ps, key, hevy))
            row['planned_seconds' if timed else 'planned_reps'] = n
        if i < len(logged):
            ds = logged[i]
            n = _num(ds.get('reps'), issues, 'reps')
            row.update(lbs=_num(ds.get('lbs'), issues, 'lbs'), tags=_tags(ds, key, hevy), done=bool(ds.get('done')))
            row['seconds' if timed else 'reps'] = n
        out.append(row)
    return out


def rows_from_doc(doc, issues=None):
    """One Firestore workout doc -> {'workout': {...}, 'exercises': [{..., 'sets': [...]}], 'edits': [...]}, with
    exercises keyed by exId ('key') and edits pointing at ('workout', None) or ('workout_exercise', key)."""
    issues = issues if issues is not None else Counter()
    source = doc.get('source') or 'wilo'
    hevy = source == 'hevy'
    for k in set(doc) - WORKOUT_KEYS:
        issues[f'workout field not kept: {k}'] += 1
    has_plan = bool(doc.get('plan') or doc.get('diffs') or doc.get('exercises'))
    workout = {
        'name': doc.get('name') or '', 'date': _day(doc.get('assignedFor'), issues),
        'status': doc.get('status') or 'planned', 'source': source, 'planned_by': 'wilo' if has_plan else None,
        'created_at': _when(doc.get('createdAt')), 'started_at': _when(doc.get('startedAt')),
        'updated_at': _when(doc.get('updatedAt')), 'finished_at': _when(doc.get('finishedAt')),
        'rating': None if doc.get('rating') in (None, '') else str(doc['rating']),
        'note': doc.get('note') or None,
    }
    seen, replaced, lines = _replay(doc, issues)
    plan = {x['exId']: x for x in doc.get('exercises') or [] if x.get('exId')}
    seen.update(plan)
    log = doc.get('log') or []
    keys = []
    for x in log + (doc.get('exercises') or []) + list(seen.values()):  # the log's order first
        k = x.get('exId')
        if not k:
            issues['exercise without exId (skipped)'] += 1
        elif k not in keys:
            keys.append(k)
    logged = {x['exId']: x for x in log if x.get('exId')}

    exercises = []
    for pos, k in enumerate(keys):
        p, l, g = plan.get(k), logged.get(k), seen.get(k)
        pl = p or g or {}            # the plan's version (as it is now, or as it was when taken out)
        timed = bool((pl or l).get('timed'))
        key = ((l or {}).get('custom_name') or pl.get('custom_name') or '').strip() or None
        for f in DROPPED:
            if any(x and x.get(f) not in (None, False, '', [], {}) for x in (p, l, g)):
                issues[f'exercise field not kept: {f}'] += 1
        exercises.append({
            'key': k, 'position': pos, 'typed_name': (l or pl).get('name') or '',
            'cue': pl.get('cue') or (l or {}).get('cue') or None,
            'note': (l or {}).get('note') or pl.get('note') or None,
            'timed': timed, 'tags': {}, 'tag_keys': [key] if key and not hevy else [],
            'media': (l or {}).get('media') or None, 'origin': 'plan' if k in seen else 'user',
            'status': _status(k, plan, seen, replaced, logged), 'replaced_by': replaced.get(k),
            'sets': _sets(pl.get('sets') or [], (l or {}).get('sets') or [], timed, key, hevy, issues)})
    edits = [{'at': at, 'by': 'wilo', 'target': target, 'field': f, 'old': old, 'new': new}
             for at, target, f, old, new in lines]
    if source != 'wilo':
        edits.append({'at': None, 'by': 'user', 'target': ('workout', None), 'field': 'imported', 'old': None,
                      'new': {'source': source}})
    return {'workout': workout, 'exercises': exercises, 'edits': edits}


def counts_in(doc):
    """What a doc holds, counted straight from the JSON (not through rows_from_doc): distinct exercises across the
    plan, the changes, the current plan and the log; sets = the longer of planned and logged, per exercise;
    done sets as logged."""
    ever = {}
    for x in (doc.get('plan') or []) + (doc.get('exercises') or []):
        ever[x.get('exId')] = x
    for d in doc.get('diffs') or []:
        for op in d.get('ops') or []:
            if op.get('op') in ('add', 'replace') and isinstance(op.get('exercise'), dict):
                ever[op['exercise'].get('exId')] = op['exercise']
            if op.get('op') == 'set' and 'sets' in (op.get('fields') or {}) and op.get('exId') in ever:
                ever[op['exId']] = {**ever[op['exId']], 'sets': op['fields']['sets']}
    for x in doc.get('exercises') or []:  # the plan as it is now wins
        ever[x.get('exId')] = x
    logged = {x.get('exId'): x for x in doc.get('log') or []}
    ids = (set(ever) | set(logged)) - {None}
    sets = sum(max(len((ever.get(k) or {}).get('sets') or []), len((logged.get(k) or {}).get('sets') or []))
               for k in ids)
    done = sum(1 for k in ids for s in (logged.get(k) or {}).get('sets') or [] if s.get('done'))
    return {'workouts': 1, 'exercises': len(ids), 'sets': sets, 'done sets': done}


def _insert_many(conn, table, cols, rows):
    """Insert rows, return their new ids in order."""
    from psycopg import sql
    q = sql.SQL('INSERT INTO {} ({}) VALUES ({}) RETURNING id').format(
        sql.Identifier('training', table), sql.SQL(', ').join(map(sql.Identifier, cols)),
        sql.SQL(', ').join(sql.Placeholder() * len(cols)))
    ids = []
    with conn.cursor() as cur:
        cur.executemany(q, [[_param(c, r[c]) for c in cols] for r in rows], returning=True)
        while True:
            ids.append(cur.fetchone()[0])
            if not cur.nextset():
                break
    return ids


EX_COLS = ['workout_id', 'ex_key', 'position', 'typed_name', 'cue', 'note', 'timed', 'tags', 'tag_keys', 'media',
           'origin', 'status']
SET_COLS = ['workout_exercise_id', 'position', 'planned_lbs', 'planned_reps', 'planned_seconds', 'planned_tags',
            'lbs', 'reps', 'seconds', 'tags', 'done']


def _load_one(conn, uid, doc_id, rows, issues):
    from psycopg.types.json import Jsonb
    w = rows['workout']
    wid = conn.execute(
        'INSERT INTO training.workouts (uid, doc_id, name, date, status, source, planned_by, created_at, started_at, '
        'updated_at, finished_at, rating, note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id',
        [uid, doc_id, w['name'], w['date'], w['status'], w['source'], w['planned_by'], w['created_at'],
         w['started_at'], w['updated_at'], w['finished_at'], w['rating'], w['note']]).fetchone()[0]
    exs = [{**x, 'workout_id': wid, 'ex_key': x['key']} for x in rows['exercises']]
    ex_ids = dict(zip([x['key'] for x in exs], _insert_many(conn, 'workout_exercises', EX_COLS, exs))) if exs else {}
    for x in exs:
        if x['replaced_by'] in ex_ids:
            conn.execute('UPDATE training.workout_exercises SET replaced_by = %s WHERE id = %s',
                         [ex_ids[x['replaced_by']], ex_ids[x['key']]])
    sets = [{**s, 'workout_exercise_id': ex_ids[x['key']]} for x in exs for s in x['sets']]
    if sets:
        _insert_many(conn, 'sets', SET_COLS, sets)
    for e in rows['edits']:
        kind, key = e['target']
        target = wid if kind == 'workout' else ex_ids.get(key)
        if target is None:
            issues['plan change on an exercise that has no row'] += 1
            continue
        conn.execute(
            'INSERT INTO training.edits (workout_id, at, by, source, target_kind, target_id, field, old, new) '
            "VALUES (%s, coalesce(%s::timestamptz, now()), %s, 'import', %s, %s, %s, %s, %s)",
            [wid, e['at'], e['by'], kind, target, e['field'],
             None if e['old'] is None else Jsonb(e['old']), None if e['new'] is None else Jsonb(e['new'])])


def load(conn, out=print):
    """Rebuild the training tables from public.workouts in one transaction, then check the counts. A mismatch
    raises RuntimeError, which rolls everything back. Exercises link to a lift only on an exact name match (the
    user's decided name first, then the catalog): imported names never make lifts. Returns the check."""
    issues, want = Counter(), {}
    docs = conn.execute('SELECT uid, doc_id, data FROM public.workouts ORDER BY uid, doc_id').fetchall()
    with conn.transaction():
        conn.execute('TRUNCATE ' + ', '.join(f'training.{t}' for t in TRAINING_TABLES) + ' RESTART IDENTITY')
        for uid, doc_id, doc in docs:
            want.setdefault(doc.get('source') or 'wilo', Counter()).update(counts_in(doc))
            _load_one(conn, uid, doc_id, rows_from_doc(doc, issues), issues)
        conn.execute('UPDATE training.workout_exercises we SET lift_id = ln.lift_id FROM training.workouts w, '
                     'training.lift_names ln WHERE w.id = we.workout_id AND ln.uid = w.uid '
                     'AND ln.typed_name = we.typed_name')
        conn.execute('UPDATE training.workout_exercises we SET lift_id = l.id FROM training.lifts l '
                     'WHERE we.lift_id IS NULL AND l.name = we.typed_name')
        check = _check(conn, want)
        _report(check, issues, conn, out)
        bad = [f'{src} {what}: {n_in} in, {n_out} out' for src, row in check.items()
               for what, (n_in, n_out) in row.items() if n_in != n_out]
        if bad:
            raise RuntimeError('COUNT MISMATCH, nothing loaded (rolled back):\n  ' + '\n  '.join(bad))
    return {'check': check, 'issues': dict(issues)}


def _check(conn, want):
    got = {}
    for src, w, x, s, d in conn.execute(
            'SELECT w.source, count(DISTINCT w.id), count(DISTINCT we.id), count(s.id), '
            'count(s.id) FILTER (WHERE s.done) FROM training.workouts w '
            'LEFT JOIN training.workout_exercises we ON we.workout_id = w.id '
            'LEFT JOIN training.sets s ON s.workout_exercise_id = we.id GROUP BY w.source'):
        got[src] = dict(zip(WHAT, (w, x, s, d)))
    return {src: {k: (want.get(src, {}).get(k, 0), got.get(src, {}).get(k, 0)) for k in WHAT}
            for src in sorted(set(want) | set(got))}


def _report(check, issues, conn, out):
    out(f'{"source":10} {"what":10} {"in":>7} {"out":>7}')
    for src, row in check.items():
        for what, (n_in, n_out) in row.items():
            out(f'{src:10} {what:10} {n_in:>7} {n_out:>7}{"" if n_in == n_out else "   <-- MISMATCH"}')
    edits = conn.execute('SELECT field, count(*) FROM training.edits GROUP BY field ORDER BY 2 DESC, 1').fetchall()
    out('edits: ' + (', '.join(f'{f} {n}' for f, n in edits) or 'none'))
    linked, total = conn.execute('SELECT count(lift_id), count(*) FROM training.workout_exercises').fetchone()
    out(f'exercises linked to a lift: {linked} of {total}')
    out('not mapped cleanly:' + (' none' if not issues else ''))
    for k, n in sorted(issues.items()):
        out(f'  {k}: {n}')


def main():
    import psycopg
    from wilo import pg
    url = os.environ.get('DATABASE_URL')
    if not url:
        print('DATABASE_URL is not set', file=sys.stderr)
        return 2
    with psycopg.connect(url) as conn:
        pg.migrate(conn)
        conn.autocommit = True  # load() runs its own transaction
        try:
            load(conn)
        except RuntimeError as e:
            print(e, file=sys.stderr)
            return 1
    print('loaded')
    return 0


if __name__ == '__main__':
    sys.exit(main())
