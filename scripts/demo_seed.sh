#!/usr/bin/env bash
# Get the Agent Hub ready for visitors (docs/evening-scenario.md 6). Safe to re-run: what exists is kept.
#
#   scripts/demo_seed.sh                              Hub at http://127.0.0.1:8400 (docker compose)
#   scripts/demo_seed.sh --base https://<cloudfront>/hub     the cloud Hub (the CloudFront root works too)
#
# 1. accounts lg01..lg10 with DEMO_PASSWORD from .env; when it is empty a short one (lg-1234) is made,
#    saved in .env and printed (HUB_SIGNUP_CODE is sent along when set)
# 2. the cloud agents workout, diet and health: registered from their Agent Cards, shared in every
#    account's catalog (a person who disconnects one finds it in search and connects it again) and
#    connected with every permission they ask for (the Hub hands partner agents their token itself).
#    One that is connected but not ready (it lost its token, e.g. after a restart) is connected again.
# 3. the open-source A2A agents (google-calendar, n8n, documentation, mock): registered and shared in
#    every account's catalog; people connect them themselves. Those that do not answer are skipped.
#
# Card URLs are fetched by the Hub, so they are addresses the Hub reaches:
#   PARTNER_CARDS   comma list; default: the compose services (http://workout:9101 ...) and then
#                   127.0.0.1:9101-9103 for a local Hub, http://partners.swe.internal:9101-9103 for a
#                   cloud Hub
#   ECOSYSTEM_CARDS comma list; default: the compose services (http://google-calendar:8080 ...) and
#                   then 127.0.0.1:8081-8084 locally, http://ecosystem.swe.internal:8081-8084 in the cloud
# Needs curl, jq and HOME_USER_TOKEN in .env. Tokens are never printed.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
command -v jq >/dev/null || { echo "needs jq (brew install jq)" >&2; exit 2; }
ENV_FILE=$ROOT/.env
[ -f "$ENV_FILE" ] && { set -a; . "$ENV_FILE"; set +a; }

BASE=http://127.0.0.1:8400
while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE=${2:?--base needs a URL}; shift 2 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
BASE=${BASE%/}
TOKEN=${HOME_USER_TOKEN:?HOME_USER_TOKEN missing in .env (scripts/setup.sh adds it)}

code="" resp=""
call() { # method path [json] [token]: sets $code and $resp (no token for "-")
  local out auth=${4:-$TOKEN}
  local args=(-s -m 30 -w '\n%{http_code}' -X "$1" -H 'content-type: application/json')
  [ "$auth" = - ] || args+=(-H "Authorization: Bearer $auth")
  [ -n "${3:-}" ] && args+=(--data-binary "$3")
  out=$(curl "${args[@]}" "$BASE$2") || out=$'\n000'
  code=${out##*$'\n'} resp=${out%$'\n'*}
}
reason() { jq -r '.detail.reason_code // .detail // empty' <<<"$resp" 2>/dev/null | head -c 200; }
say() { printf '\033[1;36m▸ %s\033[0m\n' "$*"; }

# The CloudFront root given instead of the Hub: the Hub is under /hub.
call GET /health "" -
if [ "$code" != 200 ]; then
  BASE_HUB=$BASE/hub
  if curl -fs -m 10 -o /dev/null "$BASE_HUB/health"; then BASE=$BASE_HUB; fi
  call GET /health "" -
fi
[ "$code" = 200 ] || { echo "the Hub does not answer at $BASE/health (HTTP $code)" >&2; exit 1; }
call GET /auth/me
[ "$code" = 200 ] || { echo "HOME_USER_TOKEN is not accepted by $BASE (HTTP $code)" >&2; exit 1; }
host=$(sed -E 's#^[a-z]+://([^/:]+).*#\1#' <<<"$BASE")
case "$host" in 127.0.0.1|localhost) LOCAL=1 ;; *) LOCAL="" ;; esac
echo "Hub $BASE"

# --- 1. accounts --------------------------------------------------------------------------
PASSWORD=${DEMO_PASSWORD:-}
if [ -z "$PASSWORD" ]; then
  PASSWORD=$(printf 'lg-%04d' $((RANDOM % 10000)))
  if [ -f "$ENV_FILE" ] && grep -q '^DEMO_PASSWORD=' "$ENV_FILE"; then
    P=$PASSWORD perl -pi -e 's/^DEMO_PASSWORD=.*$/DEMO_PASSWORD=$ENV{P}/' "$ENV_FILE"
  else
    echo "DEMO_PASSWORD=$PASSWORD" >> "$ENV_FILE"
  fi
  echo "made DEMO_PASSWORD and saved it in .env"
fi
say "accounts lg01..lg10"
made=0 kept=0 other=0
for i in $(seq -w 1 10); do
  user=lg$i
  body=$(jq -cn --arg u "$user" --arg n "LG 체험 $i" --arg p "$PASSWORD" --arg c "${HUB_SIGNUP_CODE:-}" \
    '{username: $u, name: $n, password: $p} + (if $c == "" then {} else {code: $c} end)')
  call POST /auth/signup "$body" -
  case "$code" in
    201) made=$((made + 1)) ;;
    409)
      call POST /auth/login "$(jq -cn --arg u "$user" --arg p "$PASSWORD" '{username: $u, password: $p}')" -
      if [ "$code" = 200 ]; then kept=$((kept + 1)); else other=$((other + 1)); echo "  $user exists with another password"; fi ;;
    *) echo "  $user: HTTP $code $(reason)" >&2; exit 1 ;;
  esac
done
summary="  $made made, $kept already there"
[ "$other" -gt 0 ] && summary+=", $other with another password"
echo "$summary"

# --- registering agents by card -----------------------------------------------------------------
AGENT_ID=""
discover() { # card URL candidates...: sets AGENT_ID (registered now or before); 1 if none answers
  local url
  AGENT_ID=""
  for url in "$@"; do
    call POST /agents/discover "$(jq -cn --arg u "$url" '{card_url: $u}')"
    case "$code" in
      201) AGENT_ID=$(jq -r .id <<<"$resp"); echo "  registered $AGENT_ID ($url)"; return 0 ;;
      409) AGENT_ID=$(jq -r '.detail.message' <<<"$resp" | sed -nE "s/^agent '([^']+)'.*/\1/p")
           [ -n "$AGENT_ID" ] && { echo "  $AGENT_ID was registered before"; return 0; } ;;
    esac
  done
  return 1
}
cards_of() { # env value, then defaults: one URL list per agent, `|` between candidates
  local list=$1; shift
  if [ -n "$list" ]; then tr ',' '\n' <<<"$list" | sed 's/^ *//; s/ *$//' | grep -v '^$'; else printf '%s\n' "$@"; fi
}

# --- 2. the cloud agents -------------------------------------------------------------------------
say "cloud agents workout, diet, health"
if [ -n "$LOCAL" ]; then
  defaults=("http://workout:9101|http://127.0.0.1:9101" "http://diet:9102|http://127.0.0.1:9102" \
            "http://health:9103|http://127.0.0.1:9103")
else
  defaults=(http://partners.swe.internal:9101 http://partners.swe.internal:9102 http://partners.swe.internal:9103)
fi
partners=()
while IFS= read -r entry; do
  IFS='|' read -r -a candidates <<<"$entry"
  if discover "${candidates[@]}"; then partners+=("$AGENT_ID")
  else echo "  no answer from ${entry//|/ or } ($(reason))" >&2; fi
done < <(cards_of "${PARTNER_CARDS:-}" "${defaults[@]}")
# Shared: an account sees only shared agents, its own and what is connected, so without this a
# disconnected cloud agent disappears from everyone's search.
for agent in "${partners[@]}"; do
  call POST "/agents/$agent/share" '{"shared": true}'
  [ "$code" = 200 ] || echo "  share $agent: HTTP $code $(reason)" >&2
done

connect() { # agent id: connect with every permission it asks for; prints what happened
  call POST /connections "$(jq -cn --arg a "$1" '{agent_id: $a}')"
  if [ "$code" = 201 ]; then
    local launch; launch=$(jq -r '.launch // "-"' <<<"$resp")
    if jq -e '.token != null' >/dev/null <<<"$resp"; then
      echo "  connected $1, but its token was shown instead of handed over (HUB_PARTNER_HOSTS?)"
    else
      echo "  connected $1 ($launch)"
    fi
  else
    echo "  $1: HTTP $code $(reason)" >&2
  fi
}
scenario_agents() { call GET /scenarios/evening; [ "$code" = 200 ] && jq -c '.agents' <<<"$resp" || echo '[]'; }
states=$(scenario_agents)
for agent in "${partners[@]}"; do
  connected=$(jq -r --arg a "$agent" '.[] | select(.id == $a) | .connected' <<<"$states")
  ready=$(jq -r --arg a "$agent" '.[] | select(.id == $a) | .ready' <<<"$states")
  if [ -z "$connected" ]; then  # not a scenario agent: ask the Hub directly
    call GET "/agents/$agent"; connected=$(jq -r .connected <<<"$resp"); ready=true
  fi
  if [ "$connected" = true ] && [ "$ready" = true ]; then
    echo "  $agent is connected and ready"
  elif [ "$connected" = true ]; then
    call GET "/connections?agent_id=$agent&active=true"
    conn=$(jq -r '.[0].id // empty' <<<"$resp")
    [ -n "$conn" ] && call DELETE "/connections/$conn"
    echo "  $agent was connected but not ready: connecting again"
    connect "$agent"
  else
    connect "$agent"
  fi
done

# --- 3. the open-source A2A agents ----------------------------------------------------------------
say "open-source A2A agents"
if [ -n "$LOCAL" ]; then
  defaults=("http://google-calendar:8080|http://127.0.0.1:8081" "http://n8n:8080|http://127.0.0.1:8082" \
            "http://documentation:8080|http://127.0.0.1:8083" "http://mock:8080|http://127.0.0.1:8084")
else
  defaults=(http://ecosystem.swe.internal:8081 http://ecosystem.swe.internal:8082 \
            http://ecosystem.swe.internal:8083 http://ecosystem.swe.internal:8084)
fi
shared=() skipped=0
while IFS= read -r entry; do
  IFS='|' read -r -a candidates <<<"$entry"
  if discover "${candidates[@]}"; then
    call POST "/agents/$AGENT_ID/share" '{"shared": true}'
    if [ "$code" = 200 ]; then shared+=("$AGENT_ID"); else echo "  share $AGENT_ID: HTTP $code $(reason)" >&2; fi
  else
    skipped=$((skipped + 1)); echo "  skipped ${entry//|/ or } (no answer)"
  fi
done < <(cards_of "${ECOSYSTEM_CARDS:-}" "${defaults[@]}")

# --- summary ------------------------------------------------------------------------------------
for _ in 1 2 3 4 5 6; do  # partners report ready a moment after the handoff (the Hub caches 5 s)
  states=$(scenario_agents)
  jq -e 'all(.[]; .ready)' >/dev/null <<<"$states" && break
  sleep 2
done
say "summary"
echo "  Hub:       $BASE"
echo "  accounts:  lg01..lg10  password: $PASSWORD"
echo "  partners:  $(jq -r 'map("\(.id) \(if .connected then "connected" else "not connected" end), \(if .ready then "ready" else "not ready" end)") | join("; ")' <<<"$states")"
catalog="${shared[*]:-(none)}"
[ "$skipped" -gt 0 ] && catalog+=" ($skipped skipped)"
echo "  catalog:   $catalog"
