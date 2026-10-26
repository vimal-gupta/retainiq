FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=5 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# deps first for layer caching (project itself is not installed; code runs from /app)
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY shared ./shared
COPY sidequest_agent ./sidequest_agent
COPY week01/session06/src/gateway ./week01/session06/src/gateway

# The database is PostgreSQL (the compose `db` service, or any managed Postgres via DATABASE_URL). Nothing is baked in:
# the app creates its schema on start, and SEED_DEMO_DATA=1 fills an EMPTY database with synthetic demo clinics.
# /app/data holds only the request audit log (JSONL, no patient data), on a volume so it survives rebuilds.
ENV AUDIT_LOG=/app/data/web_audit.jsonl
RUN mkdir -p /app/data

RUN useradd --system --uid 10001 app && chown -R app /app/data
USER app
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/healthz')" || exit 1

# Single worker: rate limits and token budget are in-process state.
CMD ["uvicorn", "sidequest_agent.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
