FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_NO_CACHE=1

WORKDIR /app

# uv (project is managed with uv locally; same lockfile in the image)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
COPY bms_notifier ./bms_notifier

RUN uv sync --frozen --no-dev \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app

ENV PATH="/app/.venv/bin:$PATH" \
    DATABASE_PATH=/data/bookmyshow.db

USER appuser

CMD ["python", "-m", "bms_notifier"]
