#!/usr/bin/env bash
# Build the images for linux/arm64 (Fargate ARM64; native on an Apple Silicon Mac) and push them to
# ECR, tagged with the git short sha (+ -dirty with uncommitted changes) and latest:
#   swe/services  services/Dockerfile   Hub, Studio, Collector, Device Gateway
#   swe/agents    agents/Dockerfile     the runner: the home (LG Home Agent) and Studio's agents
#   swe/partners  partners/Dockerfile   workout, diet, health
#   swe/web       web/Dockerfile        the two screens: Agent Cloud and the smart home (phone) app
#   infra/aws/build_push.sh [services] [agents] [partners] [web] (default: all four)
# The ecosystem agents run their published ghcr.io images.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
command -v docker >/dev/null || die "Docker is needed"
docker info >/dev/null 2>&1 || die "Docker is not running"
docker buildx version >/dev/null 2>&1 || die "docker buildx is needed"

ACCOUNT=$(account_id)
REGISTRY="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
TAG=${TAG:-$(image_tag)}
case $TAG in *-dirty) warn "uncommitted changes: images are tagged $TAG" ;; esac
targets=${*:-$REPOS}

say "ECR login ($REGISTRY)"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null

for name in $targets; do
  case $name in
    services) context=$ROOT/services file=$ROOT/services/Dockerfile ;;
    agents) context=$ROOT file=$ROOT/agents/Dockerfile ;;
    partners) context=$ROOT/partners file=$ROOT/partners/Dockerfile ;;
    web) context=$ROOT/web file=$ROOT/web/Dockerfile ;;
    *) die "unknown image $name (services, agents, partners or web)" ;;
  esac
  repo="$REGISTRY/swe/$name"
  say "$name -> $repo:$TAG"
  args=""
  [ "$name" = agents ] && args="--build-arg AGENT_RUNTIME=runner"
  # shellcheck disable=SC2086 # $args is empty or one option
  docker buildx build --platform linux/arm64 -f "$file" $args \
    -t "$repo:$TAG" -t "$repo:latest" --push "$context"
  ok "$name"
done
echo "next: infra/aws/deploy.sh   (it deploys tag $TAG; TAG=<tag> to choose another)" >&2
