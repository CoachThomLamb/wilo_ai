"""
Firestore -> the Postgres tables (#241). Reads Firestore (never writes it) and loads the docs straight into the
modeled tables: there is no JSON copy in between.

    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.pg_load           dry run: counts the docs (cheap)
    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.pg_load --write   read every doc once and load

scripts/pg_local.sh load [--write] fills DATABASE_URL in for the local container.

What it reads, and where it goes:
    users/{uid}                          -> app.users                        (wilo/app_load.py)
    users/{uid}/coach/profile            -> app.coach_profiles
    exercise_media/{slug}                -> app.exercise_media
    users/{uid}/workouts/{id}            -> training.*                       (wilo/training_load.py)
    chat_threads/{id}, its turns, usage  -> traces.turns / llm_calls / tool_calls  (wilo/traces_load.py)
    chat_feedback/{chatId}               -> traces.feedback
Not read: days, events, todos, OAuth docs, the old assigned/completed backups, chat_spend and chat_usage (spend and
usage are queries on traces), the coach's records doc (training.records is a view).

Each loader is idempotent, so running it again brings Postgres up to date. --write costs one read per doc and
refuses to go over the daily budget unless --force. It prints counts only, never names, uids or text.
"""

import argparse
import json
import os
import sys

from wilo import app_load, pg, traces_load, training_load

READ_BUDGET = 40_000  # Firestore's free tier is 50k reads a day for the whole app (#225)
GROUPS = ('workouts', 'coach', 'turns', 'usage')  # collection groups read, filtered by path below


def _parts(snap):
    return snap.reference.path.split('/')


def read_firestore(fs):
    """Every doc the loaders need, as plain dicts. One read per doc: top-level collections are streamed, the
    subcollections read as collection groups and sorted out by path."""
    docs = {'users': {}, 'profiles': {}, 'media': {}, 'workouts': [], 'threads': {}, 'feedback': {}}
    for s in fs.collection('users').stream():
        docs['users'][s.id] = pg.plain(s.to_dict())
    for s in fs.collection('exercise_media').stream():
        docs['media'][s.id] = pg.plain(s.to_dict())
    for s in fs.collection('chat_feedback').stream():
        docs['feedback'][s.id] = pg.plain(s.to_dict())
    thread = lambda chat_id: docs['threads'].setdefault(chat_id, {'thread': {}, 'turns': [], 'usage': []})
    for s in fs.collection('chat_threads').stream():
        thread(s.id)['thread'] = pg.plain(s.to_dict())
    for s in fs.collection_group('workouts').stream():
        p = _parts(s)
        if len(p) == 4 and p[0] == 'users':
            docs['workouts'].append((p[1], s.id, pg.plain(s.to_dict())))
    for s in fs.collection_group('coach').stream():
        p = _parts(s)
        if len(p) == 4 and p[0] == 'users' and s.id == 'profile':
            docs['profiles'][p[1]] = pg.plain(s.to_dict())
    for sub in ('turns', 'usage'):
        for s in fs.collection_group(sub).stream():
            p = _parts(s)
            if len(p) == 4 and p[0] == 'chat_threads':
                thread(p[1])[sub].append(pg.plain(s.to_dict()))
    return docs


def count_firestore(fs):
    """How many docs read_firestore() will read, by aggregation queries (about 1 read per 1,000 docs)."""
    count = lambda q: int(q.count().get()[0][0].value)
    out = {c: count(fs.collection(c)) for c in ('users', 'exercise_media', 'chat_feedback', 'chat_threads')}
    out.update({f'*/{g}': count(fs.collection_group(g)) for g in GROUPS})
    return out


def load_all(conn, docs, out=print):
    """Run the three loaders over docs (read_firestore's shape). Returns their reports."""
    return {'app': app_load.load(conn, docs['users'], docs['profiles'], docs['media'], out),
            'training': training_load.load(conn, docs['workouts'], out),
            'traces': traces_load.load(conn, docs['threads'], docs['feedback'], out)}


def main(argv=None):
    p = argparse.ArgumentParser(description='Load Firestore into the Postgres at $DATABASE_URL (#241).')
    p.add_argument('--write', action='store_true', help='read and load (default: count the docs only)')
    p.add_argument('--force', action='store_true', help='load even if it costs more reads than the daily budget')
    args = p.parse_args(argv)
    url = os.environ.get('DATABASE_URL')
    if args.write and not url:
        print('DATABASE_URL is not set (scripts/pg_local.sh url)', file=sys.stderr)
        return 2
    from wilo import data as wilo_data
    fs = wilo_data.connect()
    counts = count_firestore(fs)
    total = sum(counts.values())
    print(json.dumps({'docs': total, 'by collection': counts}, indent=2))
    if not args.write:
        return 0
    if total > READ_BUDGET and not args.force:
        print(f'{total} reads is over the {READ_BUDGET} budget (free tier: 50k a day for the whole app); '
              'pass --force to go anyway', file=sys.stderr)
        return 1
    docs = read_firestore(fs)
    with pg.connect(url) as conn:
        try:
            load_all(conn, docs)
        except RuntimeError as e:  # the training loader's count check; nothing of it was loaded
            print(e, file=sys.stderr)
            return 1
    print('loaded')
    return 0


if __name__ == '__main__':
    sys.exit(main())
