FROM node:22-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml ./
RUN uv sync --no-dev --no-install-project --no-cache && \
    mkdir /app/data && chown 10001:10001 /app/data
ENV PYTHONPATH=/app/src PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY alembic.ini ./
COPY migrations/ migrations/
COPY src/ src/
COPY --from=ui /ui/dist frontend/dist
USER 10001:10001
CMD ["uvicorn", "guardian.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
