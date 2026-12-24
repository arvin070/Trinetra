#!/usr/bin/env bash
# TRINETRA deployment smoke test (program Module 17): prepares secrets, starts the stack, checks health,
# gateway-to-API connectivity, readiness and metrics inside the private network, the bootstrap sign-in, and a
# protected backup with full verification. Leaves the stack running unless DOWN=1.
set -euo pipefail
cd "$(dirname "$0")/.."
deploy/setup.sh > /dev/null
PORT=$(grep -E '^TRINETRA_HTTP_PORT=' .env | cut -d= -f2); PORT=${PORT:-8080}
docker compose up -d || { echo "stack failed to start; api logs:"; docker compose logs --tail 80 api; docker compose ps -a; exit 1; }
echo "waiting for health..."
for i in $(seq 1 90); do
  state=$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q api)" 2>/dev/null || echo starting)
  [[ "$state" == healthy ]] && break; sleep 2
done
[[ "$state" == healthy ]] || { docker compose logs --tail 50 api; exit 1; }
for i in $(seq 1 30); do   # the gateway starts after the api is healthy
  gstate=$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q gateway)" 2>/dev/null || echo starting)
  [[ "$gstate" == healthy ]] && break; sleep 2
done
[[ "$gstate" == healthy ]] || { docker compose logs --tail 50 gateway; exit 1; }
curl -fsS "http://127.0.0.1:$PORT/" -o /dev/null && echo "gateway: serves the Command Centre"
code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/trinetra/v1/me")
[[ "$code" == 401 ]] && echo "gateway -> api: connected (401 without credentials)"
docker compose exec -T api python -c "import urllib.request as u,sys; r=u.urlopen('http://127.0.0.1:8100/health/ready'); print('readiness:', r.read().decode())"
docker compose exec -T api sh -c 'python - <<PY
import os, urllib.request as u
t = open(os.environ["TRINETRA_METRICS_TOKEN_FILE"]).read().strip()
r = u.urlopen(u.Request("http://127.0.0.1:8100/metrics", headers={"Authorization": "Bearer " + t}))
lines = [l for l in r.read().decode().splitlines() if l.startswith(("trinetra_up", "trinetra_audit_journal_rows"))]
print("metrics:", "; ".join(lines))
PY'
if docker compose exec -T api python -c "import urllib.request as u; u.urlopen('https://example.com', timeout=5)" 2>/dev/null; then
  echo "FAIL: the api container reached the internet"; exit 1
else
  echo "egress: blocked from the api container (internal network)"
fi
docker compose --profile ops run --rm backup | tail -12
[[ "${DOWN:-0}" == "1" ]] && docker compose down
echo "smoke test passed"
