# Bug Hunt CTF backend image (API + worker share this image; the compose
# services override this ENTRYPOINT to select their process, because a compose
# `command` would only be appended to it). Pinned multi-arch digest, never
# "latest".
# Runtime verification: the image has NOT been built in this environment; the
# Dockerfile is validated by `docker compose config` and a lint self-check only.
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# postgresql-client provides psql for scripts/migrate.sh and the db bootstrap.
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt backend/requirements-dev.txt /app/backend/
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend /app/backend
COPY scripts /app/scripts

# Non-root runtime user; the artifact store is writable by it.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/data/artifacts \
    && chown -R appuser:appuser /app
USER appuser

WORKDIR /app/backend
EXPOSE 8100
ENTRYPOINT ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]