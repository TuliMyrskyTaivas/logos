#!/bin/sh
set -e

# Apply any pending database migrations (as the PostgreSQL superuser, using
# POSTGRES_*) before starting the API server.
cd /logos/eign
alembic upgrade head

exec "$@"
