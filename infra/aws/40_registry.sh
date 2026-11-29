#!/usr/bin/env bash
# ECR repositories for the images build_push.sh pushes, each keeping its last 10 images:
#   swe/services  Hub, Studio, Collector, Device Gateway (services/Dockerfile)
#   swe/agents    the agents runner (agents/Dockerfile): the home (LG Home Agent) and, in cloud
#                 mode, the agents made in Studio
#   swe/partners  the workout, diet and health agents (partners/)
# The ecosystem agents run their published ghcr.io images; they need no repository. Safe to re-run.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
tmpdir

cat >"$SWE_TMP/lifecycle.json" <<'JSON'
{"rules": [{"rulePriority": 1, "description": "keep the last 10 images",
  "selection": {"tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": 10},
  "action": {"type": "expire"}}]}
JSON

say "ECR repositories"
for name in $REPOS; do
  repo="swe/$name"
  uri=$(q ecr describe-repositories --query "repositories[?repositoryName=='$repo'] | [0].repositoryUri")
  if [ -z "$uri" ]; then
    uri=$(q ecr create-repository --repository-name "$repo" --image-tag-mutability MUTABLE \
      --image-scanning-configuration scanOnPush=true --tags Key=Project,Value="$PROJECT" \
      --query repository.repositoryUri)
  fi
  aws ecr put-lifecycle-policy --repository-name "$repo" \
    --lifecycle-policy-text "file://$SWE_TMP/lifecycle.json" >/dev/null
  ok "$uri"
done
echo "next: infra/aws/50_cluster.sh" >&2
