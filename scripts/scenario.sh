#!/usr/bin/env bash
# Checks against the running home (scripts/run_all.sh). Watch scripts/logs.sh alongside.
#   scripts/scenario.sh            base checks through the standard a2a-sdk client (scripts/a2a_probe.py)
#   scripts/scenario.sh --evening  + the evening scenario's device requests (docs/evening-scenario.md 4), sent
#                                  to the LG Home Agent by stand-ins for the cloud agents: demo_workout,
#                                  demo_diet and demo_health, registered and connected in the Hub with the
#                                  request: grants of section 3, and removed again at the end
#   scripts/scenario.sh --llm      + one natural-language request to the LG Home Agent (needs a model key)
# Needs scripts/setup.sh --local (the probe's Python), jq and openssl. Exit status 0 only if every check passed.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
set -a; . "${ENV_FILE:-$ROOT/.env}"; set +a
PY=${PYTHON:-$ROOT/.venv/bin/python}
GW=${GATEWAY_URL:-http://127.0.0.1:8100}
HUB=${HUB_URL:-http://127.0.0.1:8400}
COLLECTOR=${COLLECTOR_URL:-http://127.0.0.1:8200}
probe() { "$PY" "$ROOT/scripts/a2a_probe.py" "$@"; }
step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
control() { printf '{"type":"device.control","request_id":"%s","action":%s}' "$1" "$2"; } # request_id action-json
LIGHT_ON='{"device":"input_boolean.living_light","command":"TURN_ON"}'
for arg in "$@"; do case $arg in --evening | --llm) ;; *) echo "unknown option: $arg (use --evening, --llm)" >&2; exit 2 ;; esac; done

step "1. interop: a2a-sdk resolves the LG Home Agent's standard Agent Card (no extensions)"
probe cards
step "2. an unknown bearer token is refused (UNAUTHORIZED)"
probe send root bad "$(control scn-bad "$LIGHT_ON")" UNAUTHORIZED
step "3. the probe's own token has no request: grants, so its request is refused (UNAUTHORIZED)"
probe send root probe "$(control scn-probe "$LIGHT_ON")" UNAUTHORIZED

# --- --evening -------------------------------------------------------------------------------------
# What each stand-in may ask the LG Home Agent for (docs/evening-scenario.md 3, request:<entity>).
grants() {
  case $1 in
    diet) echo input_select.living_announcement ;;
    health) echo input_select.living_tv_content input_select.living_light_scene input_select.living_music \
      input_boolean.bedroom_light input_boolean.bedroom_ac input_number.bedroom_ac_temperature input_boolean.bedroom_sleep_mode ;;
    workout) echo input_boolean.living_tv input_select.living_tv_content input_select.living_tv_speed \
      input_boolean.living_light input_select.living_light_scene input_select.living_music ;;
  esac
}
STANDINS="workout diet health"
ID_workout="" ID_diet="" ID_health="" TOKEN_workout="" TOKEN_diet="" TOKEN_health=""
standin() { local v="$2_$1"; printf '%s' "${!v}"; } # standin <workout|diet|health> <ID|TOKEN>

hub() { # method path bearer [json]: prints the body; fails (and says why) unless the answer is 2xx
  local out code
  out=$(curl -sS -m 30 -w '\n%{http_code}' -X "$1" -H "Authorization: Bearer $3" -H 'content-type: application/json' \
    ${4:+--data-binary "$4"} "$HUB$2")
  code=${out##*$'\n'} out=${out%$'\n'*}
  if [ "${code:0:1}" != 2 ]; then echo "Hub $1 $2 answered HTTP $code: $out" >&2; return 1; fi
  printf '%s' "$out"
}

remove_standins() { # removing an agent also revokes its connection and its token
  for id in "$@"; do
    [ -n "$id" ] && curl -s -o /dev/null -m 10 -X DELETE -H "Authorization: Bearer $HOME_USER_TOKEN" "$HUB/agents/$id" || true
  done
}
remove_used() { remove_standins "$ID_workout" "$ID_diet" "$ID_health"; }

# Registered like Studio would (STUDIO_TOKEN), connected by the home user (HOME_USER_TOKEN) with every
# request: grant it asks for; the Hub hands out its token once.
connect_standin() { # name run
  local n=$1 id perms token
  perms=$(for e in $(grants "$n"); do printf '"request:%s",' "$e"; done)
  registration() { printf '{"id":"%s","name":"%s","role":"external","description":"scripts/scenario.sh stand-in for the %s agent","permissions":[%s]}' "$1" "$1" "$n" "${perms%,}"; }
  id=demo_$n
  if ! hub POST /agents "$STUDIO_TOKEN" "$(registration "$id")" >/dev/null; then
    # The Hub cannot register again the id of a stand-in an earlier run removed (connections still point at it).
    id=demo_${n}_$2
    echo "(registering $id instead)" >&2
    hub POST /agents "$STUDIO_TOKEN" "$(registration "$id")" >/dev/null
  fi
  printf -v "ID_$n" '%s' "$id"
  token=$(hub POST /connections "$HOME_USER_TOKEN" "{\"agent_id\":\"$id\"}" | jq -r '.token // empty')
  [ -n "$token" ] || { echo "the Hub gave $id no token" >&2; return 1; }
  printf -v "TOKEN_$n" '%s' "$token"
  echo "$id: $(grants "$n" | wc -w | tr -d ' ') request: grants"
}

# The home as reset leaves it, set by the devices' owner (the Gateway takes only the owner's token).
reset_home() {
  local gw="$GW/api/services"
  set_device() { curl -fsS -m 10 -X POST -H "Authorization: Bearer $AGENT_TOKEN_ROOT" -H 'content-type: application/json' "$gw/$1" -d "$2" >/dev/null; }
  for e in living_light living_tv bedroom_light bedroom_ac bedroom_sleep_mode; do
    set_device input_boolean/turn_off "{\"entity_id\":\"input_boolean.$e\"}"
  done
  for pair in living_light_scene:normal living_tv_content:none living_tv_speed:normal living_music:silent living_announcement:none; do
    set_device input_select/select_option "{\"entity_id\":\"input_select.${pair%%:*}\",\"option\":\"${pair#*:}\"}"
  done
  set_device input_number/set_value '{"entity_id":"input_number.bedroom_ac_temperature","value":24}'
}

ask() { # stand-in request_id expected-reason action-json
  A2A_TOKEN=$(standin "$1" TOKEN) probe send root "$(standin "$1" ID)" "$(control "$2" "$4")" "$3"
}

evening() {
  local run n
  run=ev$(openssl rand -hex 3)
  step "evening run $run: stand-ins registered (STUDIO_TOKEN) and connected (HOME_USER_TOKEN) in the Hub"
  remove_standins demo_workout demo_diet demo_health # left over from an interrupted run
  trap remove_used EXIT
  for n in $STANDINS; do connect_standin "$n" "$run"; done
  reset_home

  step "19:30 meal — diet: 안내 방송 meal_warning"
  ask diet "$run-1930" OK '{"device":"input_select.living_announcement","command":"SET","value":"meal_warning"}'
  step "19:50 plan accepted — workout: TV on, walking video, light on, bright scene, upbeat music (one request_id)"
  for a in '{"device":"input_boolean.living_tv","command":"TURN_ON"}' \
    '{"device":"input_select.living_tv_content","command":"SET","value":"walking"}' \
    '{"device":"input_boolean.living_light","command":"TURN_ON"}' \
    '{"device":"input_select.living_light_scene","command":"SET","value":"bright"}' \
    '{"device":"input_select.living_music","command":"SET","value":"upbeat"}'; do
    ask workout "$run-1950" OK "$a"
  done
  step "20:00 pace — workout (heart rate above target): slow video, moderate music"
  ask workout "$run-2000" OK '{"device":"input_select.living_tv_speed","command":"SET","value":"slow"}'
  ask workout "$run-2000" OK '{"device":"input_select.living_music","command":"SET","value":"moderate"}'
  step "20:10 stretch — workout: stretching video, soft light"
  ask workout "$run-2010" OK '{"device":"input_select.living_tv_content","command":"SET","value":"stretching"}'
  ask workout "$run-2010" OK '{"device":"input_select.living_light_scene","command":"SET","value":"soft"}'
  step "21:30 relax accepted — health: indirect light, calm music, breathing video"
  ask health "$run-2130" OK '{"device":"input_select.living_light_scene","command":"SET","value":"indirect"}'
  ask health "$run-2130" OK '{"device":"input_select.living_music","command":"SET","value":"calm"}'
  ask health "$run-2130" OK '{"device":"input_select.living_tv_content","command":"SET","value":"breathing"}'
  step "22:30 bedtime — health: bedroom light off, AC on at 26, sleep mode on"
  ask health "$run-2230" OK '{"device":"input_boolean.bedroom_light","command":"TURN_OFF"}'
  ask health "$run-2230" OK '{"device":"input_boolean.bedroom_ac","command":"TURN_ON"}'
  ask health "$run-2230" OK '{"device":"input_number.bedroom_ac_temperature","command":"SET","value":26}'
  ask health "$run-2230" OK '{"device":"input_boolean.bedroom_sleep_mode","command":"TURN_ON"}'
  step "07:00 morning — diet: the morning tip is refused while the bedroom sleeps (SAFETY_POLICY)"
  ask diet "$run-0700" SAFETY_POLICY '{"device":"input_select.living_announcement","command":"SET","value":"morning_tip"}'
  step "never granted — diet may not turn on the living-room TV (UNAUTHORIZED)"
  ask diet "$run-0700/tv" UNAUTHORIZED '{"device":"input_boolean.living_tv","command":"TURN_ON"}'

  step "device states"
  curl -fsS -m 10 -H "Authorization: Bearer $DASHBOARD_TOKEN" "$GW/devices" | jq -r '.[] | "\(.entity)\t\(.state)"' | column -t
  step "Collector flows of $run"
  curl -fsS -m 10 -H "Authorization: Bearer $DASHBOARD_TOKEN" "$COLLECTOR/flows?prefix=$run-&limit=100" \
    | jq -r --arg p "$run-" '[.[] | select(.flow | startswith($p))] | sort_by(.flow)[]
        | "\(.flow)\t\(.requester // "-") -> \(.entry // "-")\t\(.reason_code // "-")\t\(.events) events"' | column -t -s $'\t'
}

for arg in "$@"; do case $arg in
  --evening) evening ;;
  --llm)
    step "LLM: the LG Home Agent in plain words"
    "$ROOT/scripts/say.sh" root "거실 조명을 간접 조명으로 바꿔 줘"
    ;;
esac; done
