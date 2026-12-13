FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_NO_CACHE=1

WORKDIR /app

# uv (project is managed with uv locally; same lockfile in the image).
# Installed from PyPI rather than the ghcr.io image so the build also works
# on IPv6-only hosts (ghcr.io has no AAAA record).
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
COPY bms_notifier ./bms_notifier

RUN uv sync --frozen --no-dev \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app

ENV PATH="/app/.venv/bin:$PATH" \
    DATABASE_PATH=/data/bookmyshow.db

USER appuser

HEALTHCHECK --interval=60s --timeout=10s --start-period=180s --retries=3 \
    CMD ["python", "-m", "bms_notifier.healthcheck"]

CMD ["python", "-m", "bms_notifier"]
