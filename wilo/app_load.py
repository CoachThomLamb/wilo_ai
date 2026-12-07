"""
The app loader (#241): fill app.users, app.coach_profiles and app.exercise_media (migrations/004_app.sql) from
Firestore docs. Its input is the docs themselves; wilo/pg_load.py reads them from Firestore:

    users     {uid: users/{uid}}
    profiles  {uid: users/{uid}/coach/profile}
    media     {slug: exercise_media/{slug}}

Re-running makes the tables match the input: upserts every row and deletes the ones gone from it (a user's profile
goes with them). An empty section is NULL. It prints counts only, never names or uids.
The coach's 'records' doc isn't loaded: training.records works records out from the sets.
"""

SECTIONS = ('preferences', 'limitations', 'plan', 'notes')
MEDIA_TYPES = ('video', 'image')


def _text(v):
    return (v.strip() or None) if isinstance(v, str) else None


def _when(v):
    return v if isinstance(v, str) and v.strip() else None


def load(conn, users, profiles, media=None, out=print):
    """Make app.users / coach_profiles / exercise_media match the docs, in one transaction. Returns the counts."""
    media = media or {}
    orphans = sorted(set(profiles) - set(users))  # the FK needs the user: counted, skipped
    bad_media = [k for k, m in media.items() if m.get('type') not in MEDIA_TYPES or not m.get('key')]
    with conn.transaction():
        gone_users = conn.execute('DELETE FROM app.users WHERE NOT (uid = ANY(%s))', [list(users)]).rowcount
        for uid, u in users.items():
            conn.execute(
                'INSERT INTO app.users (uid, name, email, photo, created_at, last_sign_in) '
                'VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (uid) DO UPDATE SET name = EXCLUDED.name, '
                'email = EXCLUDED.email, photo = EXCLUDED.photo, created_at = EXCLUDED.created_at, '
                'last_sign_in = EXCLUDED.last_sign_in',
                [uid, _text(u.get('name')), _text(u.get('email')), _text(u.get('photo')), _when(u.get('createdAt')),
                 _when(u.get('lastSignIn'))])
        keep = [uid for uid in profiles if uid in users]
        gone_profiles = conn.execute('DELETE FROM app.coach_profiles WHERE NOT (uid = ANY(%s))', [keep]).rowcount
        for uid in keep:
            p = profiles[uid]
            conn.execute(
                'INSERT INTO app.coach_profiles (uid, preferences, limitations, plan, notes, updated_at) '
                'VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (uid) DO UPDATE SET preferences = EXCLUDED.preferences, '
                'limitations = EXCLUDED.limitations, plan = EXCLUDED.plan, notes = EXCLUDED.notes, '
                'updated_at = EXCLUDED.updated_at',
                [uid, *(_text(p.get(s)) for s in SECTIONS), _when(p.get('updatedAt'))])
        good = {k: m for k, m in media.items() if k not in bad_media}
        conn.execute('DELETE FROM app.exercise_media WHERE NOT (slug = ANY(%s))', [list(good)])
        for slug, m in good.items():
            conn.execute(
                'INSERT INTO app.exercise_media (slug, name, key, type, uploaded_by, at) VALUES (%s, %s, %s, %s, %s, %s) '
                'ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name, key = EXCLUDED.key, type = EXCLUDED.type, '
                'uploaded_by = EXCLUDED.uploaded_by, at = EXCLUDED.at',
                [slug, m.get('name') or '', m['key'], m['type'], m.get('by'), _when(m.get('at'))])
    n_users, n_profiles, n_media, empty = conn.execute(
        'SELECT (SELECT count(*) FROM app.users), (SELECT count(*) FROM app.coach_profiles), '
        '(SELECT count(*) FROM app.exercise_media), '
        '(SELECT count(*) FILTER (WHERE preferences IS NULL) + count(*) FILTER (WHERE limitations IS NULL) '
        ' + count(*) FILTER (WHERE plan IS NULL) + count(*) FILTER (WHERE notes IS NULL) FROM app.coach_profiles)'
    ).fetchone()
    report = {'users': n_users, 'profiles': n_profiles, 'media': n_media, 'empty sections': empty,
              'deleted users': gone_users, 'deleted profiles': gone_profiles,
              'profiles with no user (skipped)': len(orphans), 'media with no key or type (skipped)': len(bad_media)}
    out(f'in app: {n_users} users, {n_profiles} coach profiles ({empty} empty sections), {n_media} exercise media')
    for k in ('deleted users', 'deleted profiles', 'profiles with no user (skipped)',
              'media with no key or type (skipped)'):
        if report[k]:
            out(f'  {k}: {report[k]}')
    return report
