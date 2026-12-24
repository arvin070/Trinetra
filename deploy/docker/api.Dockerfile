# TRINETRA API (program Module 17). Two stages: dependencies are installed from the hash-pinned runtime lock in a
# builder, then copied into a slim runtime image that runs as an unprivileged user.
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements-runtime.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes --no-deps -r requirements-runtime.txt
COPY dfap /app/dfap
RUN /opt/venv/bin/python -m compileall -q /app/dfap

FROM python:3.13-slim
LABEL org.opencontainers.image.title="TRINETRA API" \
      org.opencontainers.image.description="TRINETRA investigation platform API (agents, evidence store, assistant)"
RUN groupadd --system --gid 10001 trinetra \
 && useradd --system --uid 10001 --gid trinetra --home-dir /app --shell /usr/sbin/nologin trinetra \
 && mkdir -p /data /backups \
 && chown trinetra:trinetra /data /backups && chmod 0700 /data /backups
COPY --from=build /opt/venv /opt/venv
COPY --from=build /app/dfap /app/dfap
COPY scripts/trinetra_admin.py scripts/trinetra_backup.py scripts/trinetra_migrate.py scripts/run_trinetra_command_centre.py /app/scripts/
WORKDIR /app
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    TRINETRA_DATA_DIR=/data TRINETRA_DATABASE_PATH=/data/trinetra.sqlite3 TRINETRA_LOG_FORMAT=json \
    TRINETRA_ISOLATE_PARSING=true
USER 10001:10001
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=4 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8100/health/ready', timeout=4).status == 200 else 1)"]
ENTRYPOINT ["python", "-m", "dfap.trinetra.serve"]
