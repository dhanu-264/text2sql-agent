# syntax=docker/dockerfile:1
FROM python:3.11-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt

# ---- tooling image: seed / ingest / verify / tests / eval (compose bind-mounts ./backend over /app for iteration)
FROM base AS dev
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY . .
CMD ["python", "-m", "app.db.seed"]

# ---- runtime image: the API only. Non-root, no test dependencies, no tests.
# One worker on purpose: the concurrency cap and Prometheus registry are per-process (scale with replicas behind nginx).
FROM base AS runtime
RUN useradd --system --uid 10001 --no-create-home app
COPY app ./app
RUN mkdir -p /app/reports && chown app:app /app/reports
USER app
EXPOSE 8000
CMD ["uvicorn", "app.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
