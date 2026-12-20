FROM node:25-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.15-slim-bookworm AS python-base
WORKDIR /app

# Keep uv and all dependency installation in the builder. The venv uses
# the same interpreter and absolute path in the final image.
FROM python-base AS dependencies
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra cloud --no-install-project --no-cache

FROM python-base AS runtime
# Refresh inherited Debian packages too. Fail on incomplete repository updates.
# Reinstall the executable without file capabilities or setuid. With all
# capabilities dropped, Linux can reject a cap_net_raw=ep binary at exec.
RUN apt-get -o APT::Update::Error-Mode=any update && \
    DEBIAN_FRONTEND=noninteractive apt-get -y --with-new-pkgs --no-install-recommends upgrade && \
    apt-get install -y --no-install-recommends ieee-data iputils-ping && \
    ping_bin="$(command -v ping)" && \
    install -m 0755 "$ping_bin" "$ping_bin.unprivileged" && \
    mv "$ping_bin.unprivileged" "$ping_bin" && \
    rm -rf /var/lib/apt/lists/*
# Remove build tools from the base interpreter, including pip's vendored
# dependencies and the bootstrap wheel bundled with ensurepip.
RUN python -m pip uninstall --yes setuptools pip && \
    rm -f /usr/local/bin/pip && \
    rm -rf /usr/local/lib/python*/ensurepip && \
    python -I -c 'from importlib.util import find_spec; assert not any(map(find_spec, ("pip", "ensurepip", "setuptools")))' && \
    install -d -o 10001 -g 10001 /app/data
COPY --from=dependencies /app/.venv /app/.venv
ENV PYTHONPATH=/app/src PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY alembic.ini pyproject.toml ./
COPY migrations/ migrations/
COPY src/ src/
COPY --from=ui /ui/dist frontend/dist
USER 10001:10001
RUN ping -V
# The host updater reads the label. The API reads the same number inside the container.
ARG GUARDIAN_BUILD=""
LABEL guardian.run="${GUARDIAN_BUILD}"
ENV GUARDIAN_BUILD="${GUARDIAN_BUILD}"
CMD ["uvicorn", "guardian.api:create_app", "--factory", "--no-access-log", "--host", "0.0.0.0", "--port", "8000"]
