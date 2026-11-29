#!/usr/bin/env bash
# Deploy the ECS services of services.json: render the task definitions (render_taskdefs.py), register
# them, create or update the services (one task each) and wait until they are stable.
#   infra/aws/deploy.sh [--extra browser] [service...]     (default: core home partners ecosystem runtime)
#   TAG=<tag> picks the image tag (default: the git short sha build_push.sh pushed).
# Needs 00_bootstrap.sh .. 60_edge.sh and build_push.sh done.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

extras=""
only=""
while [ $# -gt 0 ]; do
  case $1 in
    --extra)
      [ $# -ge 2 ] || die "--extra needs a name (browser)"
      extras="$extras --extra $2"
      shift 2
      ;;
    -*) die "usage: infra/aws/deploy.sh [--extra browser] [service...]" ;;
    *)
      only="$only $1"
      shift
      ;;
  esac
done
targets=${only:-$SERVICES}
TAG=${TAG:-$(image_tag)}
tmpdir

say "what the services need"
ACCOUNT=$(account_id)
[ -n "$(cluster_active)" ] || die "no ECS cluster $CLUSTER: run 50_cluster.sh"
SUBNETS=$(subnet_ids) || die "no subnets: run 10_network.sh"
sg_args=""
for group in swe-svc swe-run swe-eco; do
  id=$(sg_id "$group")
  [ -n "$id" ] || die "no security group $group: run 10_network.sh"
  sg_args="$sg_args --sg $group=$id"
done
EXEC_ROLE=$(role_arn swe-ecs-execution)
TASK_ROLE=$(role_arn swe-ecs-task)
[ -n "$EXEC_ROLE" ] && [ -n "$TASK_ROLE" ] || die "no swe-ecs-* roles: run 00_bootstrap.sh (as root)"
status=$(db_field DBInstanceStatus)
[ "$status" = available ] || die "swe-db is ${status:-missing}: run 30_data.sh or start.sh"
DB_HOST=$(db_field Endpoint.Address)
param_exists /swe/edge/cloud_url || die "no /swe/edge/cloud_url: run 60_edge.sh"
CLOUD_URL=$(param_value /swe/edge/cloud_url)
aws ssm describe-parameters --parameter-filters "Key=Path,Option=Recursive,Values=/swe/env" \
  --query 'Parameters[].Name' --output json |
  python3 -c 'import json, sys; print("\n".join(json.load(sys.stdin) or []))' >"$SWE_TMP/ssm-names"
[ -s "$SWE_TMP/ssm-names" ] || die "no /swe/env/* parameters: run 20_secrets.sh"
tg_args=""
for name in $(python3 "$INFRA/render_edge.py" target-groups | cut -d' ' -f1); do
  arn=$(tg_arn "$name")
  [ -n "$arn" ] || die "no target group $name: run 60_edge.sh"
  tg_args="$tg_args --tg $name=$arn"
done
registry_args=""
for svc in $SERVICES; do
  arn=$(discovery_arn "$svc")
  [ -n "$arn" ] || die "no Cloud Map service $svc: run 50_cluster.sh"
  registry_args="$registry_args --registry $svc=$arn"
done
for repo in $REPOS; do
  q ecr describe-images --repository-name "swe/$repo" --image-ids imageTag="$TAG" \
    --query 'imageDetails[0].imageTags[0]' >/dev/null || die "no image swe/$repo:$TAG: run build_push.sh (or TAG=...)"
done
ok "images $TAG, database $DB_HOST, cloud $CLOUD_URL"

only_args=""
for svc in $targets; do only_args="$only_args --only $svc"; done
# shellcheck disable=SC2086 # option lists; no value has spaces
rendered=$(python3 "$INFRA/render_taskdefs.py" --spec "$INFRA/services.json" --out "$SWE_TMP/render" \
  --account "$ACCOUNT" --region "$REGION" --tag "$TAG" --db-host "$DB_HOST" --cloud-url "$CLOUD_URL" \
  --subnets "$SUBNETS" $sg_args --execution-role "$EXEC_ROLE" --task-role "$TASK_ROLE" \
  --ssm-names "$SWE_TMP/ssm-names" $tg_args $registry_args $extras $only_args)

for svc in $rendered; do
  say "$svc"
  revision=$(q ecs register-task-definition --cli-input-json "file://$SWE_TMP/render/$svc.taskdef.json" \
    --query taskDefinition.revision)
  ok "task definition swe-$svc:$revision"
  if [ -n "$(service_active "$svc")" ]; then
    aws ecs update-service --cli-input-json "file://$SWE_TMP/render/$svc.update.json" >/dev/null
    ok "service updated"
  else
    aws ecs create-service --cli-input-json "file://$SWE_TMP/render/$svc.create.json" >/dev/null
    ok "service created"
  fi
done

say "waiting until the services are stable (a few minutes each)"
for svc in $rendered; do
  if aws ecs wait services-stable --cluster "$CLUSTER" --services "$svc"; then
    ok "$svc stable"
  else
    warn "$svc is not stable yet: aws ecs describe-services --cluster $CLUSTER --services $svc, logs in /swe/$svc"
  fi
done
echo "next: infra/aws/smoke.sh" >&2
