"""
Load exercise-name suggestions into training.name_suggestions (migrations/002_name_suggestions.sql).

    DATABASE_URL=... .venv/bin/python scripts/name_suggestions.py ml/data/name_suggestions.psv [suggested_by]

The file has one line per normalized name: key|suggested_name|movement|angle|equipment|modifiers|confidence
(modifiers comma separated, confidence h/m/l; lines starting with # are comments). Every typed name in
training.workout_exercises gets the suggestion for its key. A row someone already reviewed (status not
'suggested') is never overwritten. Prints counts and any typed names with no suggestion.

    DATABASE_URL=... .venv/bin/python scripts/name_suggestions.py --review ml/data/name_review.csv

Applies a person's review: a CSV with suggested_name,typed_name,...,modifiers,confidence,status,note
(modifiers separated by ';'). Every row marked 'accepted' or 'fixed' overwrites the suggestion for that exact
typed name and stamps reviewed_at. Rows still 'suggested' are skipped.
"""

import csv
import os
import re
import sys

import psycopg

from wilo import pg

CONFIDENCE = {'h': 'high', 'm': 'medium', 'l': 'low'}


def key(name):
    """'  Calf raise. ' -> 'calf raise': lowercase, trimmed, trailing dots dropped, spaces collapsed."""
    return re.sub(r'\s+', ' ', name.strip().rstrip('.…').strip()).lower()


def read(path):
    out = {}
    for n, line in enumerate(open(path, encoding='utf-8'), 1):
        line = line.rstrip('\n')
        if not line or line.startswith('#'):
            continue
        parts = line.split('|')
        if len(parts) != 7:
            sys.exit(f'line {n}: expected 7 fields, got {len(parts)}: {line!r}')
        k, name, movement, angle, equipment, mods, conf = parts
        if k in out:
            sys.exit(f'line {n}: duplicate key {k!r}')
        out[k] = {'suggested_name': name or None, 'movement': movement or None, 'angle': angle or None,
                  'equipment': equipment or None, 'modifiers': [m.strip() for m in mods.split(',') if m.strip()],
                  'confidence': CONFIDENCE[conf]}
    return out


def review(conn, path):
    """Apply reviewed rows from the CSV. Returns (applied, skipped, unknown typed names)."""
    applied, skipped, unknown = 0, 0, []
    for r in csv.DictReader(open(path, encoding='utf-8', newline='')):
        if r.get('status') not in ('accepted', 'fixed'):
            skipped += 1
            continue
        cur = conn.execute(
            'UPDATE training.name_suggestions SET suggested_name = %s, movement = %s, angle = %s, equipment = %s, '
            'modifiers = %s, confidence = %s, status = %s, note = %s, reviewed_at = now() WHERE typed_name = %s',
            [r['suggested_name'] or None, r['movement'] or None, r['angle'] or None, r['equipment'] or None,
             [m.strip() for m in r['modifiers'].split(';') if m.strip()], r['confidence'] or None,
             r['status'], r['note'] or None, r['typed_name']])
        if cur.rowcount:
            applied += 1
        else:
            unknown.append(r['typed_name'])
    return applied, skipped, unknown


def main(argv):
    if argv[0] == '--review':
        with psycopg.connect(os.environ['DATABASE_URL']) as conn:
            pg.migrate(conn)
            applied, skipped, unknown = review(conn, argv[1])
            conn.commit()
        print(f'reviewed rows applied: {applied}, still suggested (skipped): {skipped}, unknown: {len(unknown)}')
        for typed in unknown:
            print(f'  not in name_suggestions: {typed!r}')
        return
    path, by = argv[0], (argv[1] if len(argv) > 1 else 'claude')
    suggestions = read(path)
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        pg.migrate(conn)
        names = conn.execute('SELECT typed_name, count(*) FROM training.workout_exercises GROUP BY 1').fetchall()
        missing, written = [], 0
        for typed, uses in names:
            s = suggestions.get(key(typed))
            if s is None:
                missing.append(typed)
                continue
            cur = conn.execute(
                'INSERT INTO training.name_suggestions (typed_name, uses, suggested_name, movement, angle, '
                'equipment, modifiers, confidence, suggested_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) '
                'ON CONFLICT (typed_name) DO UPDATE SET uses = EXCLUDED.uses, '
                'suggested_name = EXCLUDED.suggested_name, movement = EXCLUDED.movement, angle = EXCLUDED.angle, '
                'equipment = EXCLUDED.equipment, modifiers = EXCLUDED.modifiers, '
                'confidence = EXCLUDED.confidence, suggested_by = EXCLUDED.suggested_by '
                "WHERE training.name_suggestions.status = 'suggested'",
                [typed, uses, s['suggested_name'], s['movement'], s['angle'], s['equipment'], s['modifiers'],
                 s['confidence'], by])
            written += cur.rowcount
        conn.commit()
        print(f'typed names: {len(names)}, written: {written}, '
              f'kept (already reviewed): {len(names) - written - len(missing)}, no suggestion: {len(missing)}')
        for typed in sorted(missing):
            print(f'  no suggestion: {typed!r} (key {key(typed)!r})')
        for row in conn.execute('SELECT confidence, count(*) FROM training.name_suggestions GROUP BY 1 ORDER BY 1'):
            print(f'  {row[0]}: {row[1]}')
        print(f"lifts suggested: {conn.execute('SELECT count(DISTINCT suggested_name) FROM training.name_suggestions').fetchone()[0]}")


if __name__ == '__main__':
    main(sys.argv[1:])
