# =============================================================================
# canslim Dockerfile — multi-stage, non-root, uv-based.
# =============================================================================

FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        tini \
 && rm -rf /var/lib/apt/lists/*

# Install uv (pinned).
COPY --from=ghcr.io/astral-sh/uv:0.5.13 /uv /usr/local/bin/uv

WORKDIR /app

# --- deps layer (cached when pyproject.toml unchanged) -----------------------
COPY pyproject.toml ./
RUN uv pip install --system --no-cache .

# --- application layer ------------------------------------------------------
COPY src ./src
COPY config ./config

# Non-root user. Compose passes `--user $(id -u):$(id -g)` per SPEC; we set a
# sensible default here for standalone runs.
RUN useradd --create-home --shell /bin/bash --uid 1000 canslim \
 && chown -R canslim:canslim /app

USER canslim

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-c", "import canslim; print(f'canslim {canslim.__version__} ready (skeleton)')"]
