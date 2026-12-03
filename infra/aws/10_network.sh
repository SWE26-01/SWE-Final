#!/usr/bin/env bash
# Network for the cloud side, found by Name/Project tags (safe to re-run):
#   VPC swe-vpc 10.42.0.0/16 (DNS on), internet gateway, public subnets swe-public-a (2a) and
#   swe-public-c (2c) with public IPs (no NAT: tasks pull images over their own public IP),
#   route table swe-public, security groups, and the Cloud Map private DNS namespace swe.internal.
# Security groups (only the ALB is reachable from outside, and only from CloudFront):
#   swe-alb  80 from the CloudFront origin-facing prefix list
#   swe-svc  core, home and partners: Hub 8400, Studio 8500, Collector 8200, Gateway 8100 from swe-alb;
#            everything from itself (core <-> home <-> partners); 8400/8200/19040 from swe-run
#   swe-run  runtime (agents made in Studio, 18700) from swe-alb and swe-svc
#   swe-eco  ecosystem agents 8081-8085 from swe-svc only
#   swe-db   PostgreSQL 5432 from swe-svc only
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

say "VPC"
VPC=$(vpc_id)
if [ -z "$VPC" ]; then
  VPC=$(q ec2 create-vpc --cidr-block 10.42.0.0/16 --tag-specifications "$(ec2_tags vpc swe-vpc)" \
    --query Vpc.VpcId)
  aws ec2 wait vpc-available --vpc-ids "$VPC"
fi
aws ec2 modify-vpc-attribute --vpc-id "$VPC" --enable-dns-support '{"Value": true}'
aws ec2 modify-vpc-attribute --vpc-id "$VPC" --enable-dns-hostnames '{"Value": true}'
ok "swe-vpc $VPC"

IGW=$(q ec2 describe-internet-gateways --filters "Name=tag:Name,Values=swe-igw" "Name=tag:Project,Values=$PROJECT" \
  --query 'InternetGateways[0].InternetGatewayId')
if [ -z "$IGW" ]; then
  IGW=$(q ec2 create-internet-gateway --tag-specifications "$(ec2_tags internet-gateway swe-igw)" \
    --query InternetGateway.InternetGatewayId)
fi
attached=$(q ec2 describe-internet-gateways --internet-gateway-ids "$IGW" --query 'InternetGateways[0].Attachments[0].VpcId')
[ "$attached" = "$VPC" ] || aws ec2 attach-internet-gateway --internet-gateway-id "$IGW" --vpc-id "$VPC"
ok "swe-igw $IGW"

RT=$(q ec2 describe-route-tables --filters "Name=tag:Name,Values=swe-public" "Name=vpc-id,Values=$VPC" \
  --query 'RouteTables[0].RouteTableId')
if [ -z "$RT" ]; then
  RT=$(q ec2 create-route-table --vpc-id "$VPC" --tag-specifications "$(ec2_tags route-table swe-public)" \
    --query RouteTable.RouteTableId)
fi
default_gw=$(q ec2 describe-route-tables --route-table-ids "$RT" \
  --query "RouteTables[0].Routes[?DestinationCidrBlock=='0.0.0.0/0'] | [0].GatewayId")
if [ -z "$default_gw" ]; then
  aws ec2 create-route --route-table-id "$RT" --destination-cidr-block 0.0.0.0/0 --gateway-id "$IGW" >/dev/null
elif [ "$default_gw" != "$IGW" ]; then
  aws ec2 replace-route --route-table-id "$RT" --destination-cidr-block 0.0.0.0/0 --gateway-id "$IGW"
fi
ok "route table swe-public $RT (0.0.0.0/0 -> $IGW)"

for spec in swe-public-a:10.42.0.0/20:ap-northeast-2a swe-public-c:10.42.16.0/20:ap-northeast-2c; do
  name=${spec%%:*}
  rest=${spec#*:}
  cidr=${rest%%:*}
  az=${rest#*:}
  SUBNET=$(subnet_id "$name")
  if [ -z "$SUBNET" ]; then
    SUBNET=$(q ec2 create-subnet --vpc-id "$VPC" --cidr-block "$cidr" --availability-zone "$az" \
      --tag-specifications "$(ec2_tags subnet "$name")" --query Subnet.SubnetId)
    aws ec2 wait subnet-available --subnet-ids "$SUBNET"
  fi
  aws ec2 modify-subnet-attribute --subnet-id "$SUBNET" --map-public-ip-on-launch
  assoc=$(q ec2 describe-route-tables --route-table-ids "$RT" \
    --query "RouteTables[0].Associations[?SubnetId=='$SUBNET'] | [0].RouteTableAssociationId")
  [ -n "$assoc" ] || aws ec2 associate-route-table --route-table-id "$RT" --subnet-id "$SUBNET" >/dev/null
  ok "$name $SUBNET ($cidr, $az)"
done

say "security groups"
ensure_sg() { # name description -> id
  local id
  id=$(sg_id "$1") || return 1
  if [ -z "$id" ]; then
    id=$(q ec2 create-security-group --group-name "$1" --description "$2" --vpc-id "$VPC" \
      --tag-specifications "$(ec2_tags security-group "$1")" --query GroupId) || return 1
  fi
  printf '%s\n' "$id"
}
# allow <group-id> <what> <ip-permissions JSON>: add an ingress rule unless it is there already.
allow() {
  local out
  if out=$(aws ec2 authorize-security-group-ingress --group-id "$1" --ip-permissions "$3" 2>&1 >/dev/null); then
    ok "$2"
  elif printf '%s' "$out" | grep -q 'InvalidPermission.Duplicate'; then
    ok "$2 (already)"
  else
    printf '%s\n' "$out" >&2
    die "cannot add the rule: $2"
  fi
}
from_group() { # port-from port-to source-group description
  printf '[{"IpProtocol": "tcp", "FromPort": %s, "ToPort": %s, "UserIdGroupPairs": [{"GroupId": "%s", "Description": "%s"}]}]' "$1" "$2" "$3" "$4"
}

ALB_SG=$(ensure_sg swe-alb "SWE ALB: HTTP from CloudFront only")
SVC_SG=$(ensure_sg swe-svc "SWE core, home and partners tasks")
RUN_SG=$(ensure_sg swe-run "SWE runtime task (agents made in Studio)")
ECO_SG=$(ensure_sg swe-eco "SWE ecosystem agents (third-party images)")
DB_SG=$(ensure_sg swe-db "SWE PostgreSQL")

CF_PL=$(q ec2 describe-managed-prefix-lists \
  --filters "Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing" \
  --query 'PrefixLists[0].PrefixListId')
[ -n "$CF_PL" ] || die "CloudFront's managed prefix list was not found in $REGION"
allow "$ALB_SG" "swe-alb: 80 from CloudFront ($CF_PL)" \
  "[{\"IpProtocol\": \"tcp\", \"FromPort\": 80, \"ToPort\": 80, \"PrefixListIds\": [{\"PrefixListId\": \"$CF_PL\", \"Description\": \"CloudFront origin-facing\"}]}]"

for pair in 8400:Hub 8500:Studio 8200:Collector 8100:Gateway 3000:Agent-Cloud 3001:Smart-home-app; do
  port=${pair%%:*}
  allow "$SVC_SG" "swe-svc: $port (${pair#*:}) from swe-alb" "$(from_group "$port" "$port" "$ALB_SG" "ALB to ${pair#*:}")"
done
allow "$SVC_SG" "swe-svc: all TCP from itself" "$(from_group 0 65535 "$SVC_SG" "core, home and partners")"
for pair in 8400:Hub 8200:Collector 19040:LG-Home-Agent; do
  port=${pair%%:*}
  allow "$SVC_SG" "swe-svc: $port (${pair#*:}) from swe-run" "$(from_group "$port" "$port" "$RUN_SG" "runtime to ${pair#*:}")"
done
allow "$RUN_SG" "swe-run: 18700 from swe-alb" "$(from_group 18700 18700 "$ALB_SG" "ALB to runtime")"
allow "$RUN_SG" "swe-run: 18700 from swe-svc" "$(from_group 18700 18700 "$SVC_SG" "Hub to runtime")"
allow "$ECO_SG" "swe-eco: 8081-8085 from swe-svc" "$(from_group 8081 8085 "$SVC_SG" "Hub to ecosystem agents")"
allow "$DB_SG" "swe-db: 5432 from swe-svc" "$(from_group 5432 5432 "$SVC_SG" "core to PostgreSQL")"

say "Cloud Map namespace $NAMESPACE"
NS=$(namespace_id)
if [ -z "$NS" ]; then
  op=$(q servicediscovery create-private-dns-namespace --name "$NAMESPACE" --vpc "$VPC" \
    --description "SWE services" --tags Key=Project,Value="$PROJECT" --query OperationId)
  operation_done() {
    local status
    status=$(q servicediscovery get-operation --operation-id "$op" --query Operation.Status)
    [ "$status" = FAIL ] && die "creating $NAMESPACE failed"
    [ "$status" = SUCCESS ]
  }
  wait_until 300 "the namespace $NAMESPACE" operation_done
  NS=$(namespace_id)
fi
ok "$NAMESPACE $NS"

cat <<EOF

vpc $VPC  subnets $(subnet_ids)
security groups  alb $ALB_SG  svc $SVC_SG  run $RUN_SG  eco $ECO_SG  db $DB_SG
next: infra/aws/20_secrets.sh
EOF
