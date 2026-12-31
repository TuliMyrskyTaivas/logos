#!/bin/sh
set -e

# Apply any pending database migrations (as the PostgreSQL superuser, using
# POSTGRES_*) before starting the services.
cd /logos/eign
alembic upgrade head

# Start the Next.js standalone frontend.
cd /logos/eign/web
HOSTNAME="${EIGN_WEB_HOST:-0.0.0.0}" PORT="${EIGN_WEB_PORT:-3000}" node server.js &
web_pid=$!

# Start the FastAPI backend (the CMD arguments).
cd /logos/eign
"$@" &
api_pid=$!

shutdown() {
    kill -TERM "$web_pid" "$api_pid" 2>/dev/null || true
}
trap shutdown TERM INT

# Keep the container alive while both processes run; if either one exits,
# stop the other so Docker can restart the container.
while kill -0 "$web_pid" 2>/dev/null && kill -0 "$api_pid" 2>/dev/null; do
    sleep 1
done

shutdown
status=0
wait "$web_pid" 2>/dev/null || status=$?
wait "$api_pid" 2>/dev/null || status=$?
exit "$status"
