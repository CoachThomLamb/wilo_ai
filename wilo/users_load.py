"""
The users loader (#241): fill app.users and app.coach_profiles (migrations/005_users_coach.sql) from the JSONB copy
of Firestore (public.users, public.coach doc 'profile'). Reads only Postgres, never Firestore.

    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.users_load

Re-running makes the tables match the copy: upserts every user and profile, and deletes the ones gone from it
(a user's profile goes with them). An empty section is NULL. It prints counts only, never names or uids.
The coach's 'records' doc isn't loaded: training.personal_records works records out from the sets.
"""

import os
import sys

USERS = """
INSERT INTO app.users (uid, name, email, photo, created_at, last_sign_in)
SELECT doc_id, nullif(data->>'name', ''), nullif(data->>'email', ''), nullif(data->>'photo', ''),
       (nullif(data->>'createdAt', ''))::timestamptz, (nullif(data->>'lastSignIn', ''))::timestamptz
FROM public.users
ON CONFLICT (uid) DO UPDATE SET name = EXCLUDED.name, email = EXCLUDED.email, photo = EXCLUDED.photo,
    created_at = EXCLUDED.created_at, last_sign_in = EXCLUDED.last_sign_in
"""

# A profile whose user isn't in public.users is skipped (the FK needs the user); counted below.
PROFILES = """
INSERT INTO app.coach_profiles (uid, preferences, limitations, plan, notes, updated_at)
SELECT c.uid, nullif(btrim(c.data->>'preferences'), ''), nullif(btrim(c.data->>'limitations'), ''),
       nullif(btrim(c.data->>'plan'), ''), nullif(btrim(c.data->>'notes'), ''),
       (nullif(c.data->>'updatedAt', ''))::timestamptz
FROM public.coach c JOIN app.users u ON u.uid = c.uid
WHERE c.doc_id = 'profile'
ON CONFLICT (uid) DO UPDATE SET preferences = EXCLUDED.preferences, limitations = EXCLUDED.limitations,
    plan = EXCLUDED.plan, notes = EXCLUDED.notes, updated_at = EXCLUDED.updated_at
"""


def load(conn, out=print):
    """Make app.users / app.coach_profiles match the JSONB copy, in one transaction. Returns the counts."""
    with conn.transaction():
        gone_users = conn.execute('DELETE FROM app.users WHERE uid NOT IN (SELECT doc_id FROM public.users)').rowcount
        conn.execute(USERS)
        gone_profiles = conn.execute("DELETE FROM app.coach_profiles WHERE uid NOT IN "
                                     "(SELECT uid FROM public.coach WHERE doc_id = 'profile')").rowcount
        conn.execute(PROFILES)
    users, profiles, orphans, empty = conn.execute(
        "SELECT (SELECT count(*) FROM app.users), (SELECT count(*) FROM app.coach_profiles), "
        "(SELECT count(*) FROM public.coach c WHERE doc_id = 'profile' AND uid NOT IN (SELECT doc_id FROM public.users)), "
        "(SELECT count(*) FILTER (WHERE preferences IS NULL) + count(*) FILTER (WHERE limitations IS NULL) "
        " + count(*) FILTER (WHERE plan IS NULL) + count(*) FILTER (WHERE notes IS NULL) FROM app.coach_profiles)"
    ).fetchone()
    report = {'users': users, 'profiles': profiles, 'empty sections': empty, 'deleted users': gone_users,
              'deleted profiles': gone_profiles, 'profiles with no user (skipped)': orphans}
    out(f'in app: {users} users, {profiles} coach profiles ({empty} empty sections)')
    for k in ('deleted users', 'deleted profiles', 'profiles with no user (skipped)'):
        if report[k]:
            out(f'  {k}: {report[k]}')
    return report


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
        load(conn)
    return 0


if __name__ == '__main__':
    sys.exit(main())
