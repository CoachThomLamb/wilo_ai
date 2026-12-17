"""
schema.sql: the whole Postgres schema in one file, as migrations/ builds it (#241). Read it to see the tables as they
are now without replaying every migration; tests/test_schema_snapshot.py fails when it's stale.

    WILO_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres .venv/bin/python scripts/schema_snapshot.py

It makes a fresh database on that (throwaway) server, applies migrations/ with wilo/pg.py, dumps it with
pg_dump --schema-only, drops the database and writes schema.sql. pg_dump runs in the postgres:17-alpine image (the
server's version, as on Render and in CI), so everyone gets the same output whatever pg_dump they have;
WILO_PG_DUMP=pg_dump uses the local one instead. The dump is normalized so it only changes when the schema does: no
comments, SET lines, owners, privileges or pg_dump's per-run \\restrict keys.
"""

import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SNAPSHOT = ROOT / 'schema.sql'
HEADER = ('-- The Postgres schema as migrations/ builds it, from scripts/schema_snapshot.py. Generated: do not edit;\n'
          '-- change a migration, then run the script (tests/test_schema_snapshot.py fails until you do).\n\n')
PG_DUMP = 'docker run --rm --network host postgres:17-alpine pg_dump'


def normalize(dump):
    """pg_dump's output without what changes from run to run or machine to machine."""
    keep = [line.rstrip() for line in dump.splitlines()
            if not line.startswith(('--', 'SET ', '\\restrict', '\\unrestrict'))
            and not line.startswith('SELECT pg_catalog.set_config(')]
    return HEADER + re.sub(r'\n{3,}', '\n\n', '\n'.join(keep)).strip() + '\n'


def dump(url):
    """The normalized schema of a fresh database built from migrations/ on the server at url."""
    import psycopg
    from psycopg.conninfo import make_conninfo
    from wilo import pg
    name = f'wilo_schema_{uuid.uuid4().hex[:8]}'
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE {name}')
        try:
            fresh = make_conninfo(url, dbname=name)
            pg.connect(fresh).close()
            cmd = shlex.split(os.environ.get('WILO_PG_DUMP', PG_DUMP))
            out = subprocess.run([*cmd, '--schema-only', '--no-owner', '--no-privileges', f'--dbname={fresh}'],
                                 capture_output=True, text=True)
            if out.returncode:
                raise RuntimeError(f'pg_dump failed ({" ".join(cmd)}): {out.stderr.strip()}')
            return normalize(out.stdout)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS {name} WITH (FORCE)')


def main():
    url = os.environ.get('WILO_TEST_DATABASE_URL')
    if not url:
        sys.exit('set WILO_TEST_DATABASE_URL to a throwaway Postgres (see tests/pg_testdb.py)')
    SNAPSHOT.write_text(dump(url))
    print(f'wrote {SNAPSHOT.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
