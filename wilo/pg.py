"""
Postgres for WILO (#241). The schema is modeled tables only, no JSON copy of Firestore (migrations/):
training (workouts, exercises, sets, edits, lifts, records view), traces (the coach chat) and app (users, coach
profiles, exercise media). They were filled once from Firestore at the cutover (2026-12-08).

The app's Postgres is WILO_DATABASE_URL: wilo/data.py reads and writes workouts and the profile here (store() in
wilo/mcp_server.py), the chat keeps its threads and turns in traces (wilo/chat.py) and the tracker goes through the
server's API (wilo/tracker_api.py). Days, events, todos and sign-in stay on Firestore.

    connect(url)   a psycopg connection with the migrations applied
    migrate(conn)  apply each migrations/NNN_*.sql not applied yet, once, in order
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / 'migrations'


def migrate(conn):
    """Apply each migrations/NNN_*.sql not applied yet, in order, once (an advisory lock keeps two servers
    starting together from both applying it)."""
    conn.execute('SELECT pg_advisory_xact_lock(241)')
    conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations '
                 '(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())')
    done = {r[0] for r in conn.execute('SELECT version FROM schema_migrations')}
    for f in sorted(MIGRATIONS.glob('*.sql')):
        if f.stem not in done:
            conn.execute(f.read_text())
            conn.execute('INSERT INTO schema_migrations (version) VALUES (%s)', [f.stem])
    conn.commit()


def connect(url):
    """A connection to the database at url with the migrations applied, in autocommit (callers open their own
    transactions)."""
    import psycopg
    conn = psycopg.connect(url)
    migrate(conn)
    conn.autocommit = True
    return conn
