# Build context: repository root (the service reuses the root models.py).

# uv binary used to install the workspace dependencies.
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv


FROM python:3.14-slim AS base

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/install

WORKDIR /logos

COPY --from=uv /uv /uvx /bin/

# Workspace metadata (only Mimir's dependencies are installed).
COPY pyproject.toml uv.lock ./
COPY mímir/pyproject.toml ./mímir/pyproject.toml
COPY eign/pyproject.toml ./eign/pyproject.toml

# Install dependencies into an isolated environment. The uv cache mount keeps
# downloaded packages between builds, so they are not re-downloaded on every
# `docker build`.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package mimir --no-dev --no-install-project


FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/install/bin:$PATH" \
    VIRTUAL_ENV="/install"

WORKDIR /logos/mímir

# Reuse the virtual environment installed in the dependencies stage.
COPY --from=base /install /install

# Logos ORM models and database config shared with the CLI importers.
COPY database.py models.py ratios.py /logos/

# Alembic migrations (config, environment and revision scripts).
COPY alembic.ini /logos/
COPY alembic /logos/alembic

# Service source.
COPY mímir/app ./app

# Apply pending migrations on startup, then start the API server.
COPY mímir/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]

EXPOSE 8443

CMD ["python", "-m", "app.main"]
