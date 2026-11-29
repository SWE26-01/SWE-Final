#!/usr/bin/env bash
# Start the cloud after stop.sh: the database, the edge if stop.sh --edge removed the ALB, then one
# task per ECS service. The home starts with its devices in their initial state.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

say "database"
status=$(db_field DBInstanceStatus)
[ -n "$status" ] || die "no swe-db: run 30_data.sh"
if [ "$status" = stopped ]; then
  aws rds start-db-instance --db-instance-identifier swe-db >/dev/null
  ok "starting swe-db"
fi
aws rds wait db-instance-available --db-instance-identifier swe-db
ok "swe-db available"

if [ -z "$(alb_arn)" ]; then
  say "the ALB was removed (stop.sh --edge): creating it again"
  "$INFRA/60_edge.sh"
fi

say "services"
started=""
for svc in $SERVICES; do
  if [ -n "$(service_active "$svc")" ]; then
    aws ecs update-service --cluster "$CLUSTER" --service "$svc" --desired-count 1 >/dev/null
    started="$started $svc"
    ok "$svc: 1 task"
  else
    warn "$svc is not deployed: run deploy.sh"
  fi
done
for svc in $started; do
  if aws ecs wait services-stable --cluster "$CLUSTER" --services "$svc"; then
    ok "$svc stable"
  else
    warn "$svc is not stable yet (see logs in /swe/$svc)"
  fi
done
echo "next: infra/aws/smoke.sh" >&2
