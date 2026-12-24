FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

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
# The version the pages and the phone show, stamped by the build from the release tag.
ARG VERSION=0.0.0-dev
ENV APP_VERSION=${VERSION}
# SECRET_KEY must be supplied at runtime (do not bake a default into the
# image — TRIVY DS-0031 flagged the previous 'change-me-in-production'
# default as critical exposure). The app should fail fast if SECRET_KEY
# is unset.

EXPOSE 5000

# Run as non-root (least-privilege). A new named volume takes its owner from the folder here.
RUN mkdir -p /data && chown -R 1000:1000 /app /data
USER 1000:1000
# Health check via TCP socket on the listening port — no extra deps,
# works for any asgi listener.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import socket,sys;s=socket.socket();s.settimeout(2);s.connect(('127.0.0.1',5000));s.close()" || exit 1
# One process: the sync lock is a file lock and the app keeps no state worth sharing.
CMD ["python", "-m", "webapp", "serve"]
