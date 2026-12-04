# Bug Hunt CTF backend image (participant API, staff API and evaluator worker
# share this image; the compose services and systemd units override this
# ENTRYPOINT to select their process, because a compose `command` would only
# be appended to it). The default process is the PARTICIPANT app
# (REM-002 Wave 4): it runs GT-free — the participant app fails closed at
# startup if any GT-flavored environment variable is set — so the image's
# out-of-the-box process is the least-privileged one. Pinned multi-arch
# digest, never "latest".
# Runtime verification: the image has NOT been built in this environment; the
# Dockerfile is validated by `docker compose config` and a lint self-check only.
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10

# postgresql-client provides psql for scripts/migrate.sh and the db bootstrap.
# Retries added for flaky networks.
RUN set -eux; \
    n=0; \
    until [ "$n" -ge 8 ]; do \
      apt-get update -o Acquire::Retries=8 -o Acquire::http::Timeout=60 -o Acquire::https::Timeout=60 && break; \
      n=$((n+1)); \
      echo "apt-get update failed, retrying ($n/8)..." >&2; \
      sleep 10; \
    done; \
    n=0; \
    until [ "$n" -ge 8 ]; do \
      apt-get install -y --no-install-recommends -o Acquire::Retries=8 -o Acquire::http::Timeout=60 -o Acquire::https::Timeout=60 postgresql-client && break; \
      n=$((n+1)); \
      echo "apt-get install failed, retrying ($n/8)..." >&2; \
      sleep 10; \
    done; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt backend/requirements-dev.txt /app/backend/
RUN set -eux; \
    n=0; \
    until [ "$n" -ge 8 ]; do \
      pip install --no-cache-dir --retries 10 --timeout 120 --default-timeout 120 -r backend/requirements.txt && break; \
      n=$((n+1)); \
      echo "pip install failed, retrying ($n/8)..." >&2; \
      sleep 15; \
    done

COPY backend /app/backend
COPY scripts /app/scripts

# Non-root runtime user; the artifact store is writable by it.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/data/artifacts \
    && chown -R appuser:appuser /app
USER appuser

WORKDIR /app/backend
# EXPOSE documents/publishes ONLY the participant port (docker run -P must not
# accidentally publish the staff API). The staff API listens on 8101 inside its
# container on the internal compose network — deliberately NOT exposed here.
EXPOSE 8100
# Default process = the participant app (GT-free by construction; see header).
# Non-default processes override the entrypoint: staff API (uvicorn
# app.staff_app:app --port 8101) and evaluator (python evaluator_worker.py) —
# see docker-compose.yml and deploy/systemd/.
ENTRYPOINT ["python", "-m", "uvicorn", "app.participant_app:app", "--host", "0.0.0.0", "--port", "8100"]