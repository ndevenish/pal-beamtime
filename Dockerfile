# syntax=docker/dockerfile:1
# pal's server: the web UI, watcher and scheduler in one process.
#
#   git submodule update --init                      # frontend/lib/diffrant
#   git describe --tags --always --dirty | sed -E 's/-([0-9]+)-g/.\1-g/' > APP_VERSION
#   podman build -t pal .                            # or docker build
#
# APP_VERSION is optional (without it the version reads "dev"): .git isn't in
# the build context, and a file, unlike a --build-arg, only invalidates the
# layers that use it.

# --- The web UI -------------------------------------------------------------
FROM docker.io/library/node:24.24.0-trixie-slim@sha256:ab7098609c8cae66ca95e00e2c3b535cf5993d3e0755da2ff62a7c08b1e24183 AS frontend

WORKDIR /src/frontend
# Dependencies first, so a source change doesn't reinstall them. diffrant is
# a file: dependency, so npm needs it now.
COPY frontend/package.json frontend/package-lock.json ./
COPY frontend/lib/diffrant ./lib/diffrant
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund

COPY frontend/ ./
COPY Dockerfile APP_VERSIO[N] /tmp/version/
# Writes ../src/pal/web/dist
RUN mkdir -p ../src/pal/web \
    && APP_VERSION="$(cat /tmp/version/APP_VERSION 2>/dev/null || echo dev)" npm run build

# --- Python dependencies and pal --------------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

FROM docker.io/library/python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build

COPY --from=uv /uv /usr/local/bin/uv
# Byte-compile for a faster start; copy (not link) out of the cache mount;
# use this image's Python, never a downloaded one.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/pal

WORKDIR /src
# The locked dependencies alone, cached until uv.lock changes
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --extra rabbitmq --no-install-project

# Then pal itself, as a normal (not editable) install with the UI and the
# version built in
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY --from=frontend /src/src/pal/web/dist ./src/pal/web/dist
COPY Dockerfile APP_VERSIO[N] /tmp/version/
RUN cp /tmp/version/APP_VERSION src/pal/BUILD_VERSION 2>/dev/null || echo dev > src/pal/BUILD_VERSION
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --extra rabbitmq --no-editable

# --- Runtime ----------------------------------------------------------------
FROM docker.io/library/python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# tini reaps the processes jobs leave behind (frontend jobs run detached).
# bash and awk run each job's run.sh.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

# Any uid works (the chart sets the one that owns the data); this is the
# default one, with no login and no home of its own.
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin pal \
    && mkdir -p /var/lib/pal /etc/pal && chown pal:pal /var/lib/pal

COPY --from=build /opt/pal /opt/pal

ENV PATH=/opt/pal/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp

USER 10001
WORKDIR /var/lib/pal
EXPOSE 8000

ENTRYPOINT ["tini", "--"]
CMD ["pal", "serve", "--visits", "/etc/pal/visits.yaml", "--host", "0.0.0.0", "--port", "8000"]
