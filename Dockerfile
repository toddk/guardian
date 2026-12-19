FROM node:22-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /usr/local/bin/uv
WORKDIR /app
# Reinstall the executable without file capabilities or setuid. With all
# capabilities dropped, Linux can reject a cap_net_raw=ep binary at exec.
RUN apt-get update && apt-get install -y --no-install-recommends ieee-data iputils-ping && \
    ping_bin="$(command -v ping)" && \
    install -m 0755 "$ping_bin" "$ping_bin.unprivileged" && \
    mv "$ping_bin.unprivileged" "$ping_bin" && \
    rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock* ./
RUN if [ -f uv.lock ]; then uv sync --locked --no-dev --extra cloud --no-install-project --no-cache; \
    else uv sync --no-dev --extra cloud --no-install-project --no-cache; fi && \
    mkdir /app/data && chown 10001:10001 /app/data
ENV PYTHONPATH=/app/src PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY alembic.ini ./
COPY migrations/ migrations/
COPY src/ src/
COPY --from=ui /ui/dist frontend/dist
USER 10001:10001
RUN ping -V
CMD ["uvicorn", "guardian.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
