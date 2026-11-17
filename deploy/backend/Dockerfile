# FastAPI backend for the paper-only trading desk.
# The moomoo CLI is a signed Go binary delivered through an npm package; its launcher is a Node script,
# so Node is required at runtime, not just at install time.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TMPDIR=/tmp \
    MOOMOO_BIN=moomoo \n    HOME=/home/desk

RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Debian bookworm ships Node 18 / npm 9, which satisfies the CLI's engines. The installer defaults to a
# musl build on Linux; force the glibc asset because this image is Debian.
ENV MOOMOO_CLI_LIBC=glibc
RUN npm install -g @moomoo/moomoo-cli@0.5.0 \
    && npm cache clean --force \
    && moomoo version

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY deploy/backend/healthcheck.py ./healthcheck.py

RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin desk \
    && mkdir -p /app/data /home/desk/.moomoo \
    && chown -R desk:desk /app /home/desk

USER desk

EXPOSE 8000

# Single worker: SQLite is a single-writer store and the engine keeps its own lock.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
