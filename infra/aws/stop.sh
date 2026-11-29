#!/usr/bin/env bash
# Stop paying for compute between demos: every ECS service to 0 tasks and the database stopped.
#   infra/aws/stop.sh           ALB and CloudFront stay (the URL keeps working, answering 503)
#   infra/aws/stop.sh --edge    also delete the ALB (about $20/month); start.sh creates it again
# Kept: data (RDS storage), images, parameters, the network, CloudFront (free when idle).
# RDS starts itself again after 7 days stopped: run stop.sh again within a week.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
edge=0
case "${1:-}" in
  "") ;;
  --edge) edge=1 ;;
  *) die "usage: infra/aws/stop.sh [--edge]" ;;
esac

say "services to 0 tasks"
stopped=""
for svc in $SERVICES; do
  if [ -n "$(service_active "$svc")" ]; then
    aws ecs update-service --cluster "$CLUSTER" --service "$svc" --desired-count 0 >/dev/null
    stopped="$stopped $svc"
    ok "$svc"
  fi
done
for svc in $stopped; do
  aws ecs wait services-stable --cluster "$CLUSTER" --services "$svc" || warn "$svc still stopping"
done

say "database"
status=$(db_field DBInstanceStatus)
case $status in
  available)
    aws rds stop-db-instance --db-instance-identifier swe-db >/dev/null
    ok "stopping swe-db (it starts itself again after 7 days)"
    ;;
  "") ok "no swe-db" ;;
  *) warn "swe-db is $status: not stopped (run stop.sh again later)" ;;
esac

if [ "$edge" = 1 ]; then
  say "ALB"
  ALB=$(alb_arn)
  if [ -n "$ALB" ]; then
    for listener in $(q elbv2 describe-listeners --load-balancer-arn "$ALB" --query 'Listeners[].ListenerArn'); do
      aws elbv2 delete-listener --listener-arn "$listener"
    done
    aws elbv2 delete-load-balancer --load-balancer-arn "$ALB"
    aws elbv2 wait load-balancers-deleted --load-balancer-arns "$ALB"
    ok "swe-alb deleted (target groups kept; start.sh brings it back)"
  else
    ok "no ALB"
  fi
fi
echo "start again: infra/aws/start.sh" >&2
