FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

WORKDIR /app

# Install dependencies
COPY webapp/requirements.txt .
# git: pip installs fieldkit from its tag.
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && pip install --no-cache-dir -r requirements.txt \
    && apt-get purge -y git && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# Copy application as a package
COPY webapp/ webapp/

# Environment variables (override in k8s/compose)
ENV DATABASE_URL=sqlite:////data/reddit_saved.db
ENV PYTHONPATH=/app
# SECRET_KEY must be supplied at runtime (do not bake a default into the
# image — TRIVY DS-0031 flagged the previous 'change-me-in-production'
# default as critical exposure). The app should fail fast if SECRET_KEY
# is unset.

EXPOSE 5000

# Use gunicorn with preload to handle DB initialization before workers fork
# Run as non-root (least-privilege).
RUN chown -R 1000:1000 /app
USER 1000:1000
# Health check via TCP socket on the listening port — no extra deps,
# works for any uvicorn/gunicorn/asgi listener.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import socket,sys;s=socket.socket();s.settimeout(2);s.connect(('127.0.0.1',5000));s.close()" || exit 1
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "120", "--preload", "webapp.app:app"]
