#!/usr/bin/env bash
# Start everything (docker-compose.yml) and wait until each part answers.
# It keeps running in Docker: `docker compose logs -f agents` follows the agents,
# `docker compose down` stops it all.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
[ -f "$ROOT/.env" ] || { echo "run scripts/setup.sh first" >&2; exit 1; }
set -a; . "$ROOT/.env"; set +a
[ -n "${OPENROUTER_API_KEY:-}" ] || echo "warning: OPENROUTER_API_KEY empty — A2A works, but agents can't answer natural-language messages and Studio needs STUDIO_LLM=rules" >&2

mkdir -p "$ROOT/logs" "$ROOT/agents/generated"
(cd "$ROOT" && docker compose up -d --build --quiet-pull 2>&1 | grep -v -e '^ *#' -e '^ *=>' || true)

wait_until() { # name compose-service command...
  local name=$1 service=$2; shift 2
  printf '%-13s' "$name"
  for _ in $(seq 1 180); do  # AGENT_RUNTIME=openclaw may wait out OpenClaw's 90 s gateway lock (run_agents.sh)
    "$@" >/dev/null 2>&1 && { echo up; return; }
    sleep 1
  done
  echo "NOT UP — see: docker compose logs $service"
}
wait_for() { wait_until "$1" "$3" curl -fs -o /dev/null "$2"; } # name url compose-service
# The runner's control API (:18700) is not published; ask inside the container.
runner_health() { (cd "$ROOT" && docker compose exec -T agents curl -fs http://127.0.0.1:18700/health); }

wait_for gateway http://127.0.0.1:8100/health gateway
wait_for collector http://127.0.0.1:8200/health collector
wait_for hub http://127.0.0.1:8400/health hub
wait_for studio http://127.0.0.1:8500/health studio
wait_for cloud-web http://127.0.0.1:3000/login cloud-web
wait_for home-web http://127.0.0.1:3001/login home-web
wait_for root http://127.0.0.1:19040/plugins/a2a/.well-known/agent-card.json agents
wait_until runner agents runner_health

cat <<EOF

Agent Cloud    http://127.0.0.1:3000          smart home app  http://127.0.0.1:3001
Agent Hub      http://127.0.0.1:8400/docs     Studio  http://127.0.0.1:8500/docs
Gateway        http://127.0.0.1:8100/devices  (virtual home; Bearer \$DASHBOARD_TOKEN)
event log      scripts/logs.sh
checks         scripts/scenario.sh [--evening] [--llm]   (needs scripts/setup.sh --local)
talk           scripts/say.sh root "거실 조명을 간접 조명으로 바꿔 줘"
stop           docker compose down
EOF
