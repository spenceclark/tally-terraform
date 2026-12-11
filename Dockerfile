# syntax=docker/dockerfile:1
#
# Tally: the session client, the FastAPI app and the chat page. The agent itself runs on Anthropic's
# platform, so this image holds no model, no sandbox and no state: no volume is needed.
#
#   docker build -t tally .
#   docker run -p 8000:8000 --env-file .env tally
#
# Configuration (all at run time, nothing baked in): ANTHROPIC_API_KEY, TALLY_AGENT_ID,
# TALLY_AGENT_VERSION, TALLY_ENVIRONMENT_ID, and optionally TALLY_COMMIT and LOGFIRE_TOKEN.

ARG PYTHON_VERSION=3.14

# ------------------------------------------------------------------ build: a venv from uv.lock
FROM python:${PYTHON_VERSION}-slim-bookworm AS build

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, in their own layer: rebuilt only when uv.lock changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ------------------------------------------------------------------ runtime
FROM python:${PYTHON_VERSION}-slim-bookworm

RUN useradd --create-home --uid 1000 tally

COPY --from=build --chown=tally:tally /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER tally
WORKDIR /app
EXPOSE 8000

# Kubernetes uses its own probes against /healthz; this is for plain `docker run`.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

CMD ["tally", "serve", "--host", "0.0.0.0", "--port", "8000"]
