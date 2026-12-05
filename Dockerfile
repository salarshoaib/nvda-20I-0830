FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src:/app \
    WALKFORWARD_PATH=/app/evidence/ml/walkforward.json

RUN apt-get update && apt-get install -y --no-install-recommends make curl tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.lock .
RUN pip install --disable-pip-version-check -r requirements.lock

COPY pyproject.toml Makefile ./
COPY src ./src
COPY tests ./tests
COPY mock_server ./mock_server
COPY scripts ./scripts
COPY evidence/ml ./evidence/ml

RUN useradd -u 10001 -m app && mkdir -p /state /evidence && chown -R app /state /evidence /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD curl -fsS http://localhost:8000/health >/dev/null || exit 1
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "nvda_agent.main"]
