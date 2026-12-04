"""
The cutover copy (#241): Firestore -> the local Postgres, every collection, as one JSONB row per doc
(migrations/001_init.sql). The training tables are then built from that copy by wilo/training_load.py.

    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.pg_copy           dry run: counts docs and reads
    DATABASE_URL=postgresql://... .venv/bin/python -m wilo.pg_copy --write   copy (reads each doc once)

scripts/pg_local.sh copy [--write] fills DATABASE_URL in for the local container.

It only reads Firestore, never writes it. The dry run costs about 1 read per 1,000 docs; --write costs one read per
doc and refuses to go over the daily budget unless --force. The app isn't touched: it keeps running on Firestore.
"""

import argparse
import json
import os
import sys

from wilo import data as wilo_data
from wilo import pg


def main(argv=None):
    p = argparse.ArgumentParser(description='Copy Firestore into the Postgres at $DATABASE_URL (#241).')
    p.add_argument('--write', action='store_true', help='copy it (default: count docs and reads only)')
    p.add_argument('--force', action='store_true', help='copy even if it costs more reads than the daily budget')
    args = p.parse_args(argv)
    url = os.environ.get('DATABASE_URL')
    if args.write and not url:
        print('DATABASE_URL is not set (scripts/pg_local.sh url)', file=sys.stderr)
        return 2
    out = pg.backfill(wilo_data.connect(), pg.Client(url) if args.write else None, args.write, args.force)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
