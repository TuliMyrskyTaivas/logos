# Build context: repository root (uv workspace)

# uv binary used to install the workspace dependencies.
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

# --- Frontend (Next.js standalone) ------------------------------------------
FROM node:22-slim AS web-build

# URL prefix the frontend is served under (empty for root, /eign behind nginx).
ARG EIGN_BASE_PATH=""
ENV EIGN_BASE_PATH=${EIGN_BASE_PATH} \
    NEXT_TELEMETRY_DISABLED=1

WORKDIR /web

# Install frontend dependencies first so they are cached between builds.
COPY eign/web/package.json eign/web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci

COPY eign/web ./
RUN npm run build


# --- Python dependencies ----------------------------------------------------
FROM python:3.14-slim AS base

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/install

WORKDIR /logos

COPY --from=uv /uv /uvx /bin/

# Workspace metadata (only Eign's dependencies are installed, without the
# optional pfx extra and dev group).
COPY pyproject.toml uv.lock ./
COPY mímir/pyproject.toml ./mímir/pyproject.toml
COPY eign/pyproject.toml ./eign/pyproject.toml

# Install dependencies into an isolated environment. The uv cache mount keeps
# downloaded packages between builds, so they are not re-downloaded on every
# `docker build`.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package eign --no-dev --no-install-project


FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NEXT_TELEMETRY_DISABLED=1 \
    PATH="/install/bin:$PATH" \
    VIRTUAL_ENV="/install"

WORKDIR /logos/eign

# Node.js runtime for the Next.js standalone server. libstdc++ is required by
# the node binary and is not installed in the slim Python base image.
COPY --from=web-build /usr/local/bin/node /usr/local/bin/node
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Reuse the virtual environment installed in the dependencies stage.
COPY --from=base /install /install

# Alembic migrations (config, environment and revision scripts).
COPY eign/alembic.ini ./
COPY eign/alembic ./alembic

# Backend source.
COPY eign/app ./app

# Frontend standalone bundle and static assets.
COPY --from=web-build /web/.next/standalone ./web
COPY --from=web-build /web/.next/static ./web/.next/static

# Apply pending migrations on startup, then start the backend and frontend.
COPY eign/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]

EXPOSE 8080 3000

CMD ["python", "-m", "app.main"]
