#!/usr/bin/env bash
# The ECS cluster `swe` (Fargate, Container Insights off), a log group /swe/<service> per ECS service
# (7 days), and a Cloud Map service per ECS service in swe.internal, so the tasks find each other as
# core, home, partners, ecosystem and runtime .swe.internal.
# Safe to re-run.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

say "ECS cluster $CLUSTER"
if [ -z "$(cluster_active)" ]; then
  aws ecs create-cluster --cluster-name "$CLUSTER" --capacity-providers FARGATE \
    --default-capacity-provider-strategy capacityProvider=FARGATE,weight=1 \
    --settings name=containerInsights,value=disabled --tags key=Project,value="$PROJECT" >/dev/null
else
  aws ecs update-cluster-settings --cluster "$CLUSTER" --settings name=containerInsights,value=disabled >/dev/null
fi
ok "$CLUSTER"

say "log groups"
for svc in $SERVICES; do
  group="/swe/$svc"
  found=$(q logs describe-log-groups --log-group-name-prefix "$group" \
    --query "logGroups[?logGroupName=='$group'] | [0].logGroupName")
  [ -n "$found" ] || aws logs create-log-group --log-group-name "$group" --tags Project="$PROJECT"
  aws logs put-retention-policy --log-group-name "$group" --retention-in-days 7
  ok "$group (7 days)"
done

say "Cloud Map services in $NAMESPACE"
NS=$(namespace_id)
[ -n "$NS" ] || die "no namespace $NAMESPACE: run 10_network.sh first"
for svc in $SERVICES; do
  arn=$(discovery_arn "$svc")
  if [ -z "$arn" ]; then
    aws servicediscovery create-service --name "$svc" --namespace-id "$NS" \
      --dns-config "NamespaceId=$NS,RoutingPolicy=MULTIVALUE,DnsRecords=[{Type=A,TTL=10}]" \
      --health-check-custom-config FailureThreshold=1 --tags Key=Project,Value="$PROJECT" >/dev/null
  fi
  ok "$svc.$NAMESPACE"
done
echo "next: infra/aws/60_edge.sh" >&2
