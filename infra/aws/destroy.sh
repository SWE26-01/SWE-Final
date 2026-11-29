#!/usr/bin/env bash
# Delete everything the infra/aws scripts made (found by name and the Project=swe tag), after you type
# the account id. Data is lost: the database is deleted without a final snapshot.
# CloudFront must be disabled before it can be deleted, which takes 5-15 minutes; the script waits.
# Left for an administrator: the IAM policy swe-deployer and the roles swe-ecs-* (printed at the end).
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
tmpdir

ACCOUNT=$(account_id)
cat >&2 <<EOF
This deletes the SWE cloud in account $ACCOUNT ($REGION): ECS services and cluster, CloudFront,
the ALB, the database (no snapshot), the images, the logs, the /swe parameters and the network.
EOF
printf 'Type the account id to go on: ' >&2
read -r answer
[ "$answer" = "$ACCOUNT" ] || die "not confirmed: nothing deleted"

say "ECS services"
if [ -n "$(cluster_active)" ]; then
  for svc in $SERVICES; do
    if [ -n "$(service_active "$svc")" ]; then
      aws ecs delete-service --cluster "$CLUSTER" --service "$svc" --force >/dev/null
      ok "deleting $svc"
    fi
  done
  for svc in $SERVICES; do
    aws ecs wait services-inactive --cluster "$CLUSTER" --services "$svc" 2>/dev/null || true
  done
  for family in $(q ecs list-task-definition-families --family-prefix swe- --status ACTIVE --query 'families'); do
    for arn in $(q ecs list-task-definitions --family-prefix "$family" --status ACTIVE --query 'taskDefinitionArns'); do
      aws ecs deregister-task-definition --task-definition "$arn" >/dev/null
    done
    ok "task definitions $family deregistered"
  done
  aws ecs delete-cluster --cluster "$CLUSTER" >/dev/null
  ok "cluster $CLUSTER"
fi

say "Cloud Map"
NS=$(namespace_id)
if [ -n "$NS" ]; then
  for id in $(q servicediscovery list-services --filters "Name=NAMESPACE_ID,Values=$NS,Condition=EQ" --query 'Services[].Id'); do
    aws servicediscovery delete-service --id "$id" || warn "Cloud Map service $id not deleted yet"
  done
  op=$(q servicediscovery delete-namespace --id "$NS" --query OperationId)
  namespace_gone() { [ "$(q servicediscovery get-operation --operation-id "$op" --query Operation.Status)" = SUCCESS ]; }
  wait_until 300 "the namespace to go" namespace_gone
  ok "$NAMESPACE"
fi

say "CloudFront"
DIST=$(distribution_id)
if [ -n "$DIST" ]; then
  aws cloudfront get-distribution-config --id "$DIST" --output json >"$SWE_TMP/dist.json"
  enabled=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["DistributionConfig"]["Enabled"])' "$SWE_TMP/dist.json")
  if [ "$enabled" = True ]; then
    etag=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["ETag"])' "$SWE_TMP/dist.json")
    python3 - "$SWE_TMP/dist.json" <<'PY'
import json, sys
path = sys.argv[1]
config = json.load(open(path))["DistributionConfig"]
config["Enabled"] = False
json.dump(config, open(path, "w"))
PY
    aws cloudfront update-distribution --id "$DIST" --if-match "$etag" --distribution-config "file://$SWE_TMP/dist.json" >/dev/null
    ok "disabled; waiting until CloudFront has deployed that (5-15 minutes)"
  fi
  rm -f "$SWE_TMP/dist.json"
  aws cloudfront wait distribution-deployed --id "$DIST"
  etag=$(q cloudfront get-distribution --id "$DIST" --query ETag)
  aws cloudfront delete-distribution --id "$DIST" --if-match "$etag"
  ok "distribution $DIST"
fi
for fn in swe-edge swe-not-found; do
  if [ -n "$(q cloudfront list-functions --query "FunctionList.Items[?Name=='$fn'] | [0].Name")" ]; then
    etag=$(q cloudfront describe-function --name "$fn" --query ETag)
    aws cloudfront delete-function --name "$fn" --if-match "$etag"
    ok "function $fn"
  fi
done
policy=$(q cloudfront list-cache-policies --type custom --query "CachePolicyList.Items[?CachePolicy.CachePolicyConfig.Name=='swe-api'] | [0].CachePolicy.Id")
if [ -n "$policy" ]; then
  etag=$(q cloudfront get-cache-policy --id "$policy" --query ETag)
  aws cloudfront delete-cache-policy --id "$policy" --if-match "$etag"
  ok "cache policy swe-api"
fi

say "ALB and target groups"
ALB=$(alb_arn)
if [ -n "$ALB" ]; then
  for listener in $(q elbv2 describe-listeners --load-balancer-arn "$ALB" --query 'Listeners[].ListenerArn'); do
    aws elbv2 delete-listener --listener-arn "$listener"
  done
  aws elbv2 delete-load-balancer --load-balancer-arn "$ALB"
  aws elbv2 wait load-balancers-deleted --load-balancer-arns "$ALB"
  ok "swe-alb"
fi
for name in $(python3 "$INFRA/render_edge.py" target-groups | cut -d' ' -f1); do
  arn=$(tg_arn "$name")
  [ -z "$arn" ] || { aws elbv2 delete-target-group --target-group-arn "$arn" && ok "$name"; }
done

say "database"
if [ -n "$(db_field DBInstanceStatus)" ]; then
  aws rds delete-db-instance --db-instance-identifier swe-db --skip-final-snapshot \
    --delete-automated-backups >/dev/null
  aws rds wait db-instance-deleted --db-instance-identifier swe-db
  ok "swe-db"
fi
group=$(q rds describe-db-subnet-groups --query "DBSubnetGroups[?DBSubnetGroupName=='swe-db-subnets'] | [0].DBSubnetGroupName")
[ -z "$group" ] || { aws rds delete-db-subnet-group --db-subnet-group-name swe-db-subnets && ok "swe-db-subnets"; }

say "images, logs, parameters"
for repo in $REPOS; do
  found=$(q ecr describe-repositories --query "repositories[?repositoryName=='swe/$repo'] | [0].repositoryName")
  [ -z "$found" ] || { aws ecr delete-repository --repository-name "swe/$repo" --force >/dev/null && ok "swe/$repo"; }
done
for svc in $SERVICES; do
  found=$(q logs describe-log-groups --log-group-name-prefix "/swe/$svc" --query "logGroups[?logGroupName=='/swe/$svc'] | [0].logGroupName")
  [ -z "$found" ] || { aws logs delete-log-group --log-group-name "/swe/$svc" && ok "/swe/$svc"; }
done
aws ssm describe-parameters --parameter-filters "Key=Path,Option=Recursive,Values=/swe" \
  --query 'Parameters[].Name' --output json |
  python3 -c 'import json, sys; print("\n".join(json.load(sys.stdin) or []))' >"$SWE_TMP/params"
while read -r name; do
  [ -z "$name" ] || { aws ssm delete-parameter --name "$name" && ok "$name"; }
done <"$SWE_TMP/params"

say "network"
VPC=$(vpc_id)
if [ -n "$VPC" ]; then
  groups=""
  for name in swe-db swe-eco swe-run swe-svc swe-alb; do
    id=$(sg_id "$name")
    [ -n "$id" ] && groups="$groups $id"
  done
  # The groups refer to each other: empty their rules first, then delete them. Network interfaces
  # of stopped tasks and the ALB may take a few minutes to go.
  for id in $groups; do
    rules=$(aws ec2 describe-security-groups --group-ids "$id" --query 'SecurityGroups[0].IpPermissions' --output json)
    [ "$rules" = "[]" ] || aws ec2 revoke-security-group-ingress --group-id "$id" --ip-permissions "$rules" >/dev/null
  done
  for id in $groups; do
    gone=0
    for _ in $(seq 1 30); do
      if aws ec2 delete-security-group --group-id "$id" 2>/dev/null; then
        gone=1
        break
      fi
      sleep 10
    done
    if [ "$gone" = 1 ]; then
      ok "security group $id"
    else
      warn "security group $id is still in use"
    fi
  done
  for name in swe-public-a swe-public-c; do
    id=$(subnet_id "$name")
    [ -z "$id" ] || { aws ec2 delete-subnet --subnet-id "$id" && ok "$name"; }
  done
  rt=$(q ec2 describe-route-tables --filters "Name=tag:Name,Values=swe-public" "Name=vpc-id,Values=$VPC" --query 'RouteTables[0].RouteTableId')
  [ -z "$rt" ] || { aws ec2 delete-route-table --route-table-id "$rt" && ok "route table"; }
  igw=$(q ec2 describe-internet-gateways --filters "Name=tag:Name,Values=swe-igw" --query 'InternetGateways[0].InternetGatewayId')
  if [ -n "$igw" ]; then
    aws ec2 detach-internet-gateway --internet-gateway-id "$igw" --vpc-id "$VPC" || true
    aws ec2 delete-internet-gateway --internet-gateway-id "$igw"
    ok "internet gateway"
  fi
  aws ec2 delete-vpc --vpc-id "$VPC"
  ok "swe-vpc"
fi

cat <<EOF

Done. Left for the account's administrator (root):
  aws iam detach-user-policy --user-name sw26A2Alite --policy-arn arn:aws:iam::$ACCOUNT:policy/swe-deployer
  then delete the policy swe-deployer and the roles swe-ecs-execution and swe-ecs-task (IAM console).
EOF
