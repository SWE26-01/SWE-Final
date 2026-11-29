#!/usr/bin/env bash
# Start the home's agents in the foreground (the `agents` container runs this; it works on a host too).
#   AGENT_RUNTIME=runner (default): one Node process, agents/runner, runs every agents/internal/<id> profile
#     (the LG Home Agent, root) and the agents made in Studio, with the control API on :18700 that the Agent
#     Hub calls (it replaces scripts/launcher.mjs). RUNNER_MODE=cloud runs only Studio's light agents (AWS).
#   AGENT_RUNTIME=openclaw: one OpenClaw gateway per agent profile plus scripts/launcher.mjs, as before.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$ROOT/logs"

if [ "${AGENT_RUNTIME:-runner}" != openclaw ]; then
  # On a host (not in Docker): the root .env, Node 24 (it runs the TypeScript sources as they are) and
  # the two packages' dependencies.
  if [ -z "${AGENT_ENV_LOADED:-}" ] && [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi
  if ! node -v 2>/dev/null | grep -qE '^v(2[4-9]|[3-9][0-9])\.'; then
    . "${NVM_DIR:-$HOME/.nvm}/nvm.sh" && nvm use 24 >/dev/null
  fi
  for pkg in home-a2a-plugin runner; do
    [ -d "$ROOT/agents/$pkg/node_modules" ] || (cd "$ROOT/agents/$pkg" && pnpm install --frozen-lockfile --prod --silent)
  done
  exec node "$ROOT/agents/runner/src/main.ts"
fi

# OpenClaw: each agent's output goes to logs/<id>.log and, prefixed, to stdout. Runs until all of them exit.
"$ROOT/scripts/oc.sh" root --version >/dev/null # mirror agents/ once before parallel starts
# A gateway that fails while starting is tried again for up to 3 minutes: when this container is
# recreated (compose up --build, down/up), OpenClaw refuses to start until the previous container's
# gateway lock in /state is 90 s old (GatewayLockNamespaceError). One that stops later stays down.
run() {
  local first=$SECONDS started
  while :; do
    started=$SECONDS
    AGENT_SKIP_SYNC=1 "$ROOT/scripts/oc.sh" "$1" gateway && return
    ((SECONDS - started > 60 || SECONDS - first > 180)) && return
    echo "failed while starting; trying again in 10 s"; sleep 10
  done
}
# Each OpenClaw gateway takes about 1 GB (not the LLM: that is OpenRouter).
for dir in "$ROOT"/agents/internal/*/; do
  id=$(basename "$dir")
  [ -f "$dir/openclaw.json5" ] || continue
  (run "$id" 2>&1 | tee "$ROOT/logs/$id.log" | sed -u "s/^/[$id] /") &
done
node "$ROOT/scripts/launcher.mjs" &
wait
