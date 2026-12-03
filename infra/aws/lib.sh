# shellcheck shell=bash
# Shared by infra/aws/*.sh (`. lib.sh`): region, names, lookups by Name/Project tags, waits, temp
# files. Works with macOS's bash 3.2. Nothing here prints a secret value.
# shellcheck disable=SC2034 # REGION, SERVICES, REPOS are for the scripts that source this
set -euo pipefail

export AWS_REGION=ap-northeast-2 AWS_DEFAULT_REGION=ap-northeast-2 AWS_PAGER=""
PROJECT=swe
CLUSTER=swe
NAMESPACE=swe.internal
REGION=$AWS_REGION
INFRA=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$INFRA/../.." && pwd)
SERVICES="core home partners ecosystem runtime web" # ECS services (services.json)
REPOS="services agents partners web"            # ECR repositories swe/<name> (build_push.sh)

say() { printf '\033[1;36m▸ %s\033[0m\n' "$*" >&2; }
ok() { printf '  \033[32m✓\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*" >&2; }
die() {
  printf '\033[1;31m✗ %s\033[0m\n' "$*" >&2
  exit 1
}

# Every script except 00_bootstrap.sh runs as the deploy user's profile (aws configure --profile
# sw26a2a). In CI the credentials come from the environment instead (SWE_CI=1).
require_profile() {
  if [ -z "${AWS_PROFILE:-}" ] && [ -z "${SWE_CI:-}" ]; then
    die "set AWS_PROFILE first, e.g.  export AWS_PROFILE=sw26a2a   (see infra/aws/README.md)"
  fi
  command -v aws >/dev/null || die "the AWS CLI v2 is not installed"
  command -v python3 >/dev/null || die "python3 is needed"
}

# `aws ... --output text` with "None" as empty. Fails when aws fails, so a lookup that errors never
# looks like "missing" (which would create a duplicate).
q() {
  local out
  out=$(aws "$@" --output text) || return 1
  [ "$out" = None ] && out=""
  printf '%s\n' "$out"
}

# A private temp dir for JSON payloads (removed on exit). Payloads with secrets go through files,
# never through the command line.
tmpdir() {
  if [ -z "${SWE_TMP:-}" ]; then
    SWE_TMP=$(mktemp -d)
    chmod 700 "$SWE_TMP"
    trap 'rm -rf "$SWE_TMP"' EXIT
  fi
}

account_id() { q sts get-caller-identity --query Account; }

# --tag-specifications value for EC2 resources.
ec2_tags() { printf 'ResourceType=%s,Tags=[{Key=Name,Value=%s},{Key=Project,Value=%s}]' "$1" "$2" "$PROJECT"; }

# --- lookups (empty output: not there) ------------------------------------------------------------
vpc_id() {
  q ec2 describe-vpcs --filters "Name=tag:Name,Values=swe-vpc" "Name=tag:Project,Values=$PROJECT" \
    --query 'Vpcs[0].VpcId'
}
subnet_id() { # name
  q ec2 describe-subnets --filters "Name=tag:Name,Values=$1" "Name=tag:Project,Values=$PROJECT" \
    --query 'Subnets[0].SubnetId'
}
subnet_ids() { # comma-separated, both public subnets
  local a c
  a=$(subnet_id swe-public-a) || return 1
  c=$(subnet_id swe-public-c) || return 1
  [ -n "$a" ] && [ -n "$c" ] || return 1
  printf '%s,%s\n' "$a" "$c"
}
sg_id() { # group name
  q ec2 describe-security-groups --filters "Name=group-name,Values=$1" "Name=tag:Project,Values=$PROJECT" \
    --query 'SecurityGroups[0].GroupId'
}
namespace_id() {
  q servicediscovery list-namespaces --filters "Name=TYPE,Values=DNS_PRIVATE,Condition=EQ" \
    --query "Namespaces[?Name=='$NAMESPACE'] | [0].Id"
}
discovery_arn() { # Cloud Map service name
  local ns
  ns=$(namespace_id) || return 1
  [ -n "$ns" ] || return 0
  q servicediscovery list-services --filters "Name=NAMESPACE_ID,Values=$ns,Condition=EQ" \
    --query "Services[?Name=='$1'] | [0].Arn"
}
alb_arn() { q elbv2 describe-load-balancers --query "LoadBalancers[?LoadBalancerName=='swe-alb'] | [0].LoadBalancerArn"; }
tg_arn() { q elbv2 describe-target-groups --query "TargetGroups[?TargetGroupName=='$1'] | [0].TargetGroupArn"; }
role_arn() { q iam list-roles --query "Roles[?RoleName=='$1'] | [0].Arn"; }
db_field() { # field of the RDS instance swe-db (DBInstanceStatus, Endpoint.Address ...)
  q rds describe-db-instances --query "DBInstances[?DBInstanceIdentifier=='swe-db'] | [0].$1"
}
cluster_active() { q ecs describe-clusters --clusters "$CLUSTER" --query "clusters[?status=='ACTIVE'] | [0].clusterName"; }
service_active() { # ECS service name; empty if the cluster or the service is missing
  local cluster
  cluster=$(cluster_active) || return 1
  [ -n "$cluster" ] || return 0
  q ecs describe-services --cluster "$CLUSTER" --services "$1" --query "services[?status=='ACTIVE'] | [0].serviceName"
}
distribution_id() { q cloudfront list-distributions --query "DistributionList.Items[?Comment=='swe-backend'] | [0].Id"; }
param_exists() { # SSM parameter name. A failing lookup stops the script (it is used in `if`).
  local found
  found=$(q ssm describe-parameters --parameter-filters "Key=Name,Values=$1" --query 'Parameters[0].Name') ||
    die "cannot look up the parameter $1"
  [ -n "$found" ]
}
# A parameter's value, for a variable only: never echo it.
param_value() { q ssm get-parameter --name "$1" --with-decryption --query Parameter.Value; }

# Git short sha of the code being deployed (+ -dirty with uncommitted changes).
image_tag() {
  local sha
  sha=$(git -C "$ROOT" rev-parse --short HEAD)
  if [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]; then
    sha="$sha-dirty"
  fi
  printf '%s\n' "$sha"
}

# wait_until <seconds> <description> <command...>: poll every 10 s until the command succeeds.
wait_until() {
  local limit=$1 what=$2 waited=0
  shift 2
  until "$@" >/dev/null; do
    [ "$waited" -lt "$limit" ] || die "gave up waiting for $what after ${limit}s"
    sleep 10
    waited=$((waited + 10))
  done
}
