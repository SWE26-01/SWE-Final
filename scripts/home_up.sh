#!/usr/bin/env bash
# Run only the home on this machine, linked to the cloud at CLOUD_URL (AWS, infra/aws/README.md):
# the agents runner (LG Home Agent), the Device Gateway, the phone app (:3001), the showcase
# (:3002) and the homelink bridge, the only way from the cloud into the home
# (docker-compose.hybrid.yml on top of docker-compose.yml).
#   scripts/home_up.sh          start or update the home, wait until it is linked
#   scripts/home_up.sh down     stop it
# Needs in .env: CLOUD_URL (printed by infra/aws/60_edge.sh) and HOME_LINK_TOKEN (the same value
# the cloud has: infra/aws/20_secrets.sh uploads it).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=$ROOT/.env
say() { printf '\033[1;36m▸ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ -f "$ENV_FILE" ] || die "no .env: run scripts/setup.sh first"
# One value of .env, without quotes. Never printed.
env_value() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"; }

CLOUD_URL=$(env_value CLOUD_URL)
while [ "${CLOUD_URL%/}" != "$CLOUD_URL" ]; do CLOUD_URL=${CLOUD_URL%/}; done
[ -n "$CLOUD_URL" ] || die "CLOUD_URL is empty in .env: put the cloud's address there (infra/aws/60_edge.sh prints it, e.g. https://d1234abcd.cloudfront.net)"
case $CLOUD_URL in
  https://*) ;;
  *) die "CLOUD_URL must start with https:// (got a different scheme)" ;;
esac
token=$(env_value HOME_LINK_TOKEN)
[ "${#token}" -ge 16 ] || die "HOME_LINK_TOKEN in .env is missing or shorter than 16 characters (scripts/setup.sh fills it; the cloud needs the same value)"
unset token
export CLOUD_URL # docker compose reads it for docker-compose.hybrid.yml

compose() {
  docker compose --project-directory "$ROOT" -f "$ROOT/docker-compose.yml" -f "$ROOT/docker-compose.hybrid.yml" "$@"
}

if [ "${1:-}" = down ]; then
  compose down
  exit 0
fi
[ -z "${1:-}" ] || die "usage: scripts/home_up.sh [down]"
docker info >/dev/null 2>&1 || die "Docker is not running"

# The home's services that docker-compose.yml has (showcase-web may not exist yet).
all=$(docker compose --project-directory "$ROOT" -f "$ROOT/docker-compose.yml" config --services)
home=""
for s in agents gateway home-web showcase-web; do
  if printf '%s\n' "$all" | grep -qx "$s"; then
    home="$home $s"
  else
    warn "docker-compose.yml has no $s service: skipped"
  fi
done

# Cloud services left from a full local run would answer instead of the cloud: stop them.
running=$(compose ps --services --status running 2>/dev/null || true)
stop=""
for s in $running; do
  case " $home homelink " in
    *" $s "*) ;;
    *) stop="$stop $s" ;;
  esac
done
if [ -n "$stop" ]; then
  say "stopping local services that run in the cloud now:$stop"
  # shellcheck disable=SC2086 # word splitting is the point
  compose stop $stop
fi

say "home services (cloud: $CLOUD_URL)"
mkdir -p "$ROOT/logs" "$ROOT/agents/generated"
# shellcheck disable=SC2086
compose up -d --build $home homelink

wait_for() { # name url: any HTTP answer counts (the screens may redirect to /login)
  printf '  %-12s' "$1"
  for _ in $(seq 1 180); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$2" || true)
    if [ -n "$code" ] && [ "$code" != 000 ]; then
      echo "up ($code)"
      return 0
    fi
    sleep 1
  done
  echo "NOT UP — see: docker compose logs $3"
  return 1
}
say "waiting for the home"
failed=0
wait_for gateway http://127.0.0.1:8100/health gateway || failed=1
wait_for root http://127.0.0.1:19040/plugins/a2a/.well-known/agent-card.json agents || failed=1
case " $home " in *" home-web "*) wait_for phone-app http://127.0.0.1:3001/ home-web || failed=1 ;; esac
case " $home " in *" showcase-web "*) wait_for showcase http://127.0.0.1:3002/ showcase-web || failed=1 ;; esac

say "the cloud"
hub=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$CLOUD_URL/hub/health" || true)
[ "$hub" = 200 ] || { warn "$CLOUD_URL/hub/health answered ${hub:-nothing}: is the cloud running? (infra/aws/start.sh)"; failed=1; }
printf '  %-12s' homelink
linked=0
for _ in $(seq 1 45); do
  if curl -s --max-time 5 "$CLOUD_URL/homelink/status" | grep -q '"online": *true'; then
    linked=1
    break
  fi
  sleep 2
done
if [ "$linked" = 1 ]; then
  echo "online"
else
  echo "OFFLINE — see: docker compose logs homelink"
  failed=1
fi

cat <<EOF

phone app   http://127.0.0.1:3001        showcase  http://127.0.0.1:3002
LG Home Agent  http://127.0.0.1:19040/plugins/a2a/.well-known/agent-card.json
cloud       $CLOUD_URL  (Agent Cloud and the phone app on Vercel use it too)
logs        docker compose logs -f homelink agents
stop        scripts/home_up.sh down
EOF
exit "$failed"
