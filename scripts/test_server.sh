#!/usr/bin/env bash
# Runs tests/server against a slonbase server.
#
#   SLONBASE_BIN    the server to run
#   DATABASE_URL    an empty PostgreSQL database it may use
#   PORT            where it listens (8098)
#
# Extra arguments go to pytest.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${SLONBASE_BIN:?}" "${DATABASE_URL:?}"
port="${PORT:-8098}"
export TEST_URL="http://127.0.0.1:$port" TEST_EMAIL="admin@example.com" TEST_PASSWORD="admin-password-1"
work="$(pwd)/.run/$port"
rm -rf "$work" && mkdir -p "$work/hooks"
cp tests/server/hooks/* "$work/hooks/"
# (the test of vectors is skipped without pgvector; CI sets TEST_VECTOR=1, so there it fails)
if psql -q "$DATABASE_URL" -c "CREATE EXTENSION IF NOT EXISTS vector" > /dev/null 2>&1; then export TEST_VECTOR=1; fi
flags=(--config "$work/slonbase.toml" --storage-path "$work/storage" --backups-path "$work/backups" --hooks-dir "$work/hooks")
"$SLONBASE_BIN" "${flags[@]}" setup --database-url "$DATABASE_URL" --email "$TEST_EMAIL" --password "$TEST_PASSWORD" > "$work/setup.log" 2>&1 ||
  { cat "$work/setup.log" >&2; exit 1; }
# (the OAuth2 test's provider is on this machine, which 2.8.3 and later refuse unless it is listed)
sed -i 's/^\[server\]$/&\noauth2_allow_hosts = ["127.0.0.1", "localhost"]/' "$work/slonbase.toml"
"$SLONBASE_BIN" "${flags[@]}" --bind "127.0.0.1:$port" --sql-console serve > "$work/server.log" 2>&1 &
server=$!
trap 'kill $server 2>/dev/null || true; wait $server 2>/dev/null || true' EXIT
for _ in $(seq 1 100); do curl -sf "$TEST_URL/api/health" > /dev/null && break; sleep 0.2; done
python -m pytest tests/server "$@" || { echo "--- server log ---"; tail -40 "$work/server.log"; exit 1; }
