# Build context: ./eign

# --- Frontend (Next.js standalone) ------------------------------------------
FROM node:22-slim AS web-build

# URL prefix the frontend is served under (empty for root, /eign behind nginx).
ARG EIGN_BASE_PATH=""
ENV EIGN_BASE_PATH=${EIGN_BASE_PATH} \
    NEXT_TELEMETRY_DISABLED=1

WORKDIR /web

# Install frontend dependencies first so they are cached between builds.
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci

COPY web ./
RUN npm run build


# --- Python dependencies ----------------------------------------------------
FROM python:3.14-slim AS base

# Install Python dependencies into an isolated prefix. The pip cache mount
# keeps downloaded wheels between builds, so packages are not re-downloaded
# on every `docker build`.
COPY requirements.txt ./requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --prefix=/install -r requirements.txt


FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NEXT_TELEMETRY_DISABLED=1

WORKDIR /logos/eign

# Node.js runtime for the Next.js standalone server. libstdc++ is required by
# the node binary and is not installed in the slim Python base image.
COPY --from=web-build /usr/local/bin/node /usr/local/bin/node
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Reuse the packages installed in the dependencies stage.
COPY --from=base /install /usr/local

# Alembic migrations (config, environment and revision scripts).
COPY alembic.ini ./
COPY alembic ./alembic

# Backend source.
COPY app ./app

# Frontend standalone bundle and static assets.
COPY --from=web-build /web/.next/standalone ./web
COPY --from=web-build /web/.next/static ./web/.next/static

# Apply pending migrations on startup, then start the backend and frontend.
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]

EXPOSE 8080 3000

CMD ["python", "-m", "app.main"]
