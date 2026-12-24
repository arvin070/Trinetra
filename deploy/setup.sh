#!/usr/bin/env bash
# Prepare a TRINETRA single-server deployment (program Module 17): owner-only secrets, data directories and .env.
# Idempotent: existing secrets and .env are never overwritten. Secrets are generated locally and never printed,
# except the one-time bootstrap administrator password, which is shown once so it can be entered at first sign-in.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p deploy/secrets deploy/var/data deploy/var/backups deploy/var/demo
chmod 700 deploy/secrets deploy/var deploy/var/data deploy/var/backups deploy/var/demo
gen() { python3 -c "import secrets,base64,sys; print($1)"; }
new() { [[ -s "deploy/secrets/$1" ]] || { gen "$2" > "deploy/secrets/$1"; chmod 600 "deploy/secrets/$1"; echo "created deploy/secrets/$1"; }; }
new audit_key "secrets.token_urlsafe(48)"
new evidence_keys "'k1:'+base64.b64encode(secrets.token_bytes(32)).decode()"
new backup_keys "'b1:'+base64.b64encode(secrets.token_bytes(32)).decode()"
new metrics_token "secrets.token_urlsafe(32)"
if [[ ! -s deploy/secrets/bootstrap_admin_password ]]; then
  gen "secrets.token_urlsafe(14)+'Aa1!'" > deploy/secrets/bootstrap_admin_password
  chmod 600 deploy/secrets/bootstrap_admin_password
  echo "Bootstrap administrator password (shown once; change it at first sign-in): $(cat deploy/secrets/bootstrap_admin_password)"
fi
if [[ ! -f .env ]]; then
  sed -e "s/^TRINETRA_UID=.*/TRINETRA_UID=$(id -u)/" -e "s/^TRINETRA_GID=.*/TRINETRA_GID=$(id -g)/" .env.example > .env
  chmod 600 .env
  echo "created .env from .env.example (review it)"
elif ! grep -qx "TRINETRA_UID=$(id -u)" .env || ! grep -qx "TRINETRA_GID=$(id -g)" .env; then
  # the api runs as this user so it can read the owner-only secret files; any other UID/GID cannot start
  sed -i -e "s/^TRINETRA_UID=.*/TRINETRA_UID=$(id -u)/" -e "s/^TRINETRA_GID=.*/TRINETRA_GID=$(id -g)/" .env
  echo "updated TRINETRA_UID/GID in .env to $(id -u):$(id -g) (the owner of deploy/secrets)"
fi
echo "ready: docker compose up -d --build"
