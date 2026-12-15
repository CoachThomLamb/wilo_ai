"""
Training data as real tables (#241, migrations/001_training.sql): workouts, their exercises and sets, and the
edits log.

    write(conn, who, kind, target_id, **fields)   the one way to change the training tables: it changes the row
                                                  and appends its line to training.edits in one transaction

Tracker, Wilo, a coach: every change goes through write(). The one exception is the loader
(wilo/training_load.py), which rebuilds the rows from Firestore's workout docs and writes the import's own edit lines.

The rows are always the current state: a set holds the plan (planned_*) and what was done side by side, a
skipped set stays with done = false, a removed exercise stays with status 'removed'. Nothing is deleted.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

# (chat thread id, traces.turns id) while the tracker's chat runs a message (wilo/chat.py), so Wilo's edits name it
CHAT_TURN = ContextVar('chat_turn', default=(None, None))

KINDS = {'workout': 'workouts', 'workout_exercise': 'workout_exercises', 'set': 'sets'}
FIELDS = {  # what write() may change, per kind
    'workout': {'name', 'date', 'status', 'planned_by', 'started_at', 'updated_at', 'finished_at', 'rating', 'note'},
    'workout_exercise': {'position', 'typed_name', 'lift_id', 'cue', 'note', 'timed', 'rest_seconds', 'tags', 'tag_keys', 'media',
                         'status', 'replaced_by'},
    'set': {'position', 'planned', 'planned_lbs', 'planned_reps', 'planned_seconds', 'planned_tags', 'lbs', 'reps', 'seconds',
            'tags', 'done', 'done_at'},
}
PARENT = {'workout': ('uid', 'doc_id'), 'workout_exercise': ('workout_id',), 'set': ('workout_exercise_id',)}
JSON_COLUMNS = {'tags', 'tag_keys', 'media', 'planned_tags'}
CREATE_ONLY = {'workout': {'source', 'created_at'}, 'workout_exercise': {'ex_key', 'origin'}}  # set once, at creation


@dataclass
class Who:
    """Who made a change and from where. by: user / wilo / a coach uid; source: tracker / chat / import."""
    by: str
    source: str
    chat_thread_id: str | None = None
    chat_turn: int | None = None
    reason: str | None = None


def _json(value):
    """A column value as JSON for the edits log."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    return value


def _param(column, value):
    from psycopg.types.json import Jsonb
    return Jsonb(value) if column in JSON_COLUMNS and value is not None else value


def _edit(conn, who, workout_id, kind, target_id, field, old, new, at=None):
    from psycopg.types.json import Jsonb
    conn.execute(
        'INSERT INTO training.edits (workout_id, at, by, source, chat_thread_id, chat_turn, target_kind, target_id, '
        'field, old, new, reason) VALUES (%s, coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
        [workout_id, at, who.by, who.source, who.chat_thread_id, who.chat_turn, kind, target_id, field,
         None if old is None else Jsonb(_json(old)), None if new is None else Jsonb(_json(new)), who.reason])


def _workout_of(conn, kind, target_id):
    q = {'workout': 'SELECT id FROM training.workouts WHERE id = %s',
         'workout_exercise': 'SELECT workout_id FROM training.workout_exercises WHERE id = %s',
         'set': 'SELECT we.workout_id FROM training.sets s JOIN training.workout_exercises we '
                'ON we.id = s.workout_exercise_id WHERE s.id = %s'}[kind]
    row = conn.execute(q, [target_id]).fetchone()
    if row is None:
        raise LookupError(f'no {kind} {target_id}')
    return row[0]


def write(conn, who, kind, target_id=None, **fields):
    """The only way to change the training tables. With target_id: change those fields of that row, one edits line
    per field that really changed. Without: add a new row (fields include its parent: uid + doc_id for a workout,
    workout_id for an exercise, workout_exercise_id for a set) and one 'created' line. Ticking a set done sets
    done_at to now unless given. Row and log go in one transaction. Returns the row's id."""
    from psycopg import sql
    if kind not in KINDS:
        raise ValueError(f'kind: one of {", ".join(KINDS)}')
    allowed = FIELDS[kind] | (set(PARENT[kind]) | CREATE_ONLY.get(kind, set()) if target_id is None else set())
    bad = sorted(set(fields) - allowed)
    if bad:
        raise ValueError(f'{kind} has no writable field {", ".join(bad)}')
    table = sql.Identifier('training', KINDS[kind])
    with conn.transaction():
        if target_id is None:
            missing = [k for k in PARENT[kind] if fields.get(k) is None]
            if missing:
                raise ValueError(f'a new {kind} needs {", ".join(missing)}')
            if kind == 'set' and fields.get('done') and 'done_at' not in fields:
                fields['done_at'] = datetime.now(timezone.utc)
            if kind == 'workout' and 'created_at' not in fields:
                fields['created_at'] = datetime.now(timezone.utc)
            cols = list(fields)
            row_id = conn.execute(sql.SQL('INSERT INTO {} ({}) VALUES ({}) RETURNING id').format(
                table, sql.SQL(', ').join(map(sql.Identifier, cols)), sql.SQL(', ').join(sql.Placeholder() * len(cols))),
                [_param(c, fields[c]) for c in cols]).fetchone()[0]
            _edit(conn, who, _workout_of(conn, kind, row_id), kind, row_id, 'created', None,
                  {k: v for k, v in fields.items() if k not in PARENT[kind]})
            return row_id
        if not fields:
            raise ValueError('nothing to change')
        ticking = kind == 'set' and fields.get('done') is True and 'done_at' not in fields
        cols = sorted({*fields, 'done', 'done_at'} if ticking else fields)
        old = conn.execute(sql.SQL('SELECT {} FROM {} WHERE id = %s FOR UPDATE').format(
            sql.SQL(', ').join(map(sql.Identifier, cols)), table), [target_id]).fetchone()
        if old is None:
            raise LookupError(f'no {kind} {target_id}')
        old = dict(zip(cols, old))
        if ticking and not old['done']:
            fields['done_at'] = datetime.now(timezone.utc)
        changed = [c for c in sorted(fields) if _json(old[c]) != _json(fields[c])]
        if not changed:
            return target_id
        conn.execute(sql.SQL('UPDATE {} SET {} WHERE id = %s').format(table, sql.SQL(', ').join(
            sql.SQL('{} = %s').format(sql.Identifier(c)) for c in changed)),
            [*(_param(c, fields[c]) for c in changed), target_id])
        workout_id = _workout_of(conn, kind, target_id)
        for c in changed:
            _edit(conn, who, workout_id, kind, target_id, c, old[c], fields[c])
        return target_id
