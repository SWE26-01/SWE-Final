#!/usr/bin/env bash
# Check the deployed cloud from outside, through CloudFront only (exit 1 if a check fails):
#   /hub/health, /studio/health, /collector/health 200   /hub/audit 404 (edge allowlist)
#   / and other paths 404   /gateway/devices without a token 401/403, other Gateway paths 404
#   /agents/<unknown>/.well-known/agent-card.json 404, runtime control paths 404
#   the ALB itself does not answer from here (CloudFront's addresses only)
#   with DASHBOARD_TOKEN in .env: the home's devices and the LG Home Agent's status
#   every ECS service runs its one task
# Waits up to 15 minutes for CloudFront to deploy first. Prints no token.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
tmpdir

CLOUD_URL=${CLOUD_URL:-}
if [ -z "$CLOUD_URL" ]; then
  param_exists /swe/edge/cloud_url || die "no /swe/edge/cloud_url: run 60_edge.sh"
  CLOUD_URL=$(param_value /swe/edge/cloud_url)
fi
CLOUD_URL=${CLOUD_URL%/}
failed=0
code() { # method path [curl options...] -> HTTP status (000: no answer)
  local method=$1 path=$2
  shift 2
  curl -s -o /dev/null -w '%{http_code}' --max-time 15 -X "$method" "$@" "$CLOUD_URL$path" || true
}
expect() { # description wanted-codes(space separated) actual
  case " $2 " in
    *" $3 "*) ok "$1: $3" ;;
    *)
      printf '  \033[31m✗\033[0m %s: %s (wanted %s)\n' "$1" "$3" "$2" >&2
      failed=1
      ;;
  esac
}

say "waiting for $CLOUD_URL"
for _ in $(seq 1 90); do
  [ "$(code GET /hub/health)" = 200 ] && break
  sleep 10
done

say "edge"
expect "GET /hub/health" 200 "$(code GET /hub/health)"
expect "GET /studio/health" 200 "$(code GET /studio/health)"
expect "GET /collector/health" 200 "$(code GET /collector/health)"
expect "GET /hub/audit (not public)" 404 "$(code GET /hub/audit)"
expect "GET / (no website)" 404 "$(code GET /)"
expect "GET /launch (runner control)" 404 "$(code GET /launch)"
expect "GET /gateway/devices without a token" "401 403" "$(code GET /gateway/devices)"
expect "POST /gateway/devices" 404 "$(code POST /gateway/devices)"
expect "POST /gateway/api/services/input_boolean/turn_on" 404 "$(code POST /gateway/api/services/input_boolean/turn_on)"
expect "GET /gateway/health" 404 "$(code GET /gateway/health)"
expect "GET /agents/no-such-agent/.well-known/agent-card.json" 404 \
  "$(code GET /agents/no-such-agent/.well-known/agent-card.json)"
expect "PUT /agents/x/settings (runner control)" 404 "$(code PUT /agents/x/settings)"
ALB=$(alb_arn)
if [ -n "$ALB" ]; then
  dns=$(q elbv2 describe-load-balancers --load-balancer-arns "$ALB" --query 'LoadBalancers[0].DNSName')
  direct=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://$dns/health" || true)
  expect "the ALB directly (CloudFront only)" "000 403" "$direct"
fi

token=""
if [ -f "$ROOT/.env" ]; then
  token=$(sed -n 's/^DASHBOARD_TOKEN=//p' "$ROOT/.env" | tail -n 1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")
fi
case $token in "" | change-me*) token="" ;; esac
if [ -n "$token" ]; then
  say "the home (with DASHBOARD_TOKEN from .env)"
  umask 077
  printf 'Authorization: Bearer %s\n' "$token" >"$SWE_TMP/auth" # a header file keeps it off the command line
  unset token
  expect "GET /gateway/devices" 200 "$(code GET /gateway/devices -H "@$SWE_TMP/auth")"
  devices=$(curl -s --max-time 15 -H "@$SWE_TMP/auth" "$CLOUD_URL/gateway/devices" |
    python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    print(len(data.get("devices", data) if isinstance(data, dict) else data))
except Exception:
    print("?")' || true)
  ok "devices at home: $devices"
  root=$(curl -s --max-time 15 -H "@$SWE_TMP/auth" "$CLOUD_URL/collector/agents" |
    python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    items = data.get("agents", data) if isinstance(data, dict) else data
    root = next((a for a in items if isinstance(a, dict) and a.get("id") == "root"), {})
    print(root.get("status") or root.get("state") or ("online" if root.get("online") else "unknown"))
except Exception:
    print("unknown")' || true)
  ok "LG Home Agent (root) per the Collector: $root"
else
  warn "no DASHBOARD_TOKEN in .env: skipped the checks of the home's devices"
fi

say "ECS services"
for svc in $SERVICES; do
  counts=$(q ecs describe-services --cluster "$CLUSTER" --services "$svc" \
    --query 'services[0].[runningCount,desiredCount]' || true)
  running=$(printf '%s' "$counts" | cut -f1)
  desired=$(printf '%s' "$counts" | cut -f2)
  if [ -n "$desired" ] && [ "$desired" != 0 ] && [ "$running" = "$desired" ]; then
    ok "$svc running $running/$desired"
  else
    printf '  \033[31m✗\033[0m %s running %s/%s\n' "$svc" "${running:-?}" "${desired:-?}" >&2
    failed=1
  fi
done

if [ "$failed" = 0 ]; then
  say "all checks passed ($CLOUD_URL)"
else
  say "some checks failed"
fi
exit "$failed"
