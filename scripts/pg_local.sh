#!/usr/bin/env bash
# The local Postgres copy of WILO (#241), in the docker container `wilo-pg` on 127.0.0.1:5432.
#
#   scripts/pg_local.sh start   start the container (makes it the first time, with a random password)
#   scripts/pg_local.sh copy [--write]   copy Firestore into the JSON tables (dry run unless --write; reads Firestore)
#   scripts/pg_local.sh load    apply migrations/ and rebuild the training tables from the JSON copy
#   scripts/pg_local.sh traces  apply migrations/ and add new chat turns to the traces tables (from the JSON copy)
#   scripts/pg_local.sh users   apply migrations/ and refresh app.users / app.coach_profiles (from the JSON copy)
#   scripts/pg_local.sh psql    open psql on it
#   scripts/pg_local.sh url     print its DATABASE_URL
#
# The password lives only in the container's settings (docker inspect), never in the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=wilo-pg
PY=${PY:-.venv/bin/python}

password() {
  docker inspect "$NAME" --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^POSTGRES_PASSWORD=//p'
}
url() { echo "postgresql://wilo:$(password)@127.0.0.1:5432/wilo"; }

case "${1:-}" in
  start)
    if docker inspect "$NAME" >/dev/null; then
      docker start "$NAME"
    else
      docker run -d --name "$NAME" --restart unless-stopped -e POSTGRES_USER=wilo -e POSTGRES_DB=wilo \
        -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" -v wilo-pgdata:/var/lib/postgresql/data \
        -p 127.0.0.1:5432:5432 postgres:17-alpine
    fi
    until docker exec "$NAME" pg_isready -U wilo; do sleep 1; done
    ;;
  copy) shift; DATABASE_URL="$(url)" "$PY" -m wilo.pg_copy "$@" ;;
  load) DATABASE_URL="$(url)" "$PY" -m wilo.training_load ;;
  traces) DATABASE_URL="$(url)" "$PY" -m wilo.traces_load ;;
  users) DATABASE_URL="$(url)" "$PY" -m wilo.users_load ;;
  psql) docker exec -it "$NAME" psql -U wilo -d wilo ;;
  url) url ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
