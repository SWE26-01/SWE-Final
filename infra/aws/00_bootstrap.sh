#!/usr/bin/env bash
# Run ONCE by the account's root user or an administrator, with the default AWS CLI profile
# (BOOTSTRAP_PROFILE=<name> for another one). Safe to re-run. It
#   - creates or updates the customer-managed policy swe-deployer (deploy-policy.json, with this
#     account's id) and attaches it to the IAM user that deploys (DEPLOY_USER, default sw26A2Alite),
#   - creates the roles the ECS tasks use: swe-ecs-execution (pull images, write logs, read the
#     /swe/* parameters) and swe-ecs-task (ECS Exec),
#   - creates the service-linked roles of ECS, Elastic Load Balancing and RDS if missing.
# It prints no secret and creates no access key.
set -euo pipefail
. "$(dirname "$0")/lib.sh"

export AWS_PROFILE=${BOOTSTRAP_PROFILE:-default}
DEPLOY_USER=${DEPLOY_USER:-sw26A2Alite}
command -v aws >/dev/null || die "the AWS CLI v2 is not installed"
tmpdir

ACCOUNT=$(account_id)
say "bootstrap in account $ACCOUNT (profile $AWS_PROFILE)"
caller=$(q sts get-caller-identity --query Arn)
case $caller in
  *":user/$DEPLOY_USER") die "this is the deploy user itself; run it as root or an administrator" ;;
esac

# --- the deploy policy ---------------------------------------------------------------------------
POLICY_ARN="arn:aws:iam::$ACCOUNT:policy/swe-deployer"
sed "s/\${ACCOUNT_ID}/$ACCOUNT/g" "$INFRA/deploy-policy.json" >"$SWE_TMP/policy.json"
python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "$SWE_TMP/policy.json"
existing=$(q iam list-policies --scope Local --query "Policies[?PolicyName=='swe-deployer'] | [0].Arn")
if [ -n "$existing" ]; then
  # A managed policy keeps at most 5 versions: drop the oldest non-default one first.
  count=$(q iam list-policy-versions --policy-arn "$POLICY_ARN" --query 'length(Versions)')
  if [ "$count" -ge 5 ]; then
    # shellcheck disable=SC2016 # backticks are JMESPath literals
    oldest=$(q iam list-policy-versions --policy-arn "$POLICY_ARN" \
      --query 'sort_by(Versions[?IsDefaultVersion==`false`], &CreateDate)[0].VersionId')
    aws iam delete-policy-version --policy-arn "$POLICY_ARN" --version-id "$oldest"
  fi
  aws iam create-policy-version --policy-arn "$POLICY_ARN" \
    --policy-document "file://$SWE_TMP/policy.json" --set-as-default >/dev/null
  ok "policy swe-deployer updated"
else
  aws iam create-policy --policy-name swe-deployer --policy-document "file://$SWE_TMP/policy.json" \
    --description "Deploys the SWE cloud side (infra/aws) in ap-northeast-2" \
    --tags Key=Project,Value="$PROJECT" >/dev/null
  ok "policy swe-deployer created"
fi
q iam get-user --user-name "$DEPLOY_USER" --query User.UserName >/dev/null ||
  die "IAM user $DEPLOY_USER not found (DEPLOY_USER=<name> to use another one)"
aws iam attach-user-policy --user-name "$DEPLOY_USER" --policy-arn "$POLICY_ARN"
ok "swe-deployer attached to $DEPLOY_USER"

# --- roles for the ECS tasks -----------------------------------------------------------------
# The execution role keeps ECS's documented trust policy; the task role also pins the account
# and the region's ECS tasks (confused-deputy protection, documented for task roles).
cat >"$SWE_TMP/trust-execution.json" <<JSON
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Service": "ecs-tasks.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
JSON
cat >"$SWE_TMP/trust-task.json" <<JSON
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Service": "ecs-tasks.amazonaws.com"}, "Action": "sts:AssumeRole",
  "Condition": {"StringEquals": {"aws:SourceAccount": "$ACCOUNT"},
                "ArnLike": {"aws:SourceArn": "arn:aws:ecs:$REGION:$ACCOUNT:*"}}}]}
JSON
cat >"$SWE_TMP/execution-extra.json" <<JSON
{"Version": "2012-10-17", "Statement": [
  {"Sid": "ReadSweParameters", "Effect": "Allow", "Action": ["ssm:GetParameters", "ssm:GetParameter"],
   "Resource": "arn:aws:ssm:$REGION:$ACCOUNT:parameter/swe/*"},
  {"Sid": "WriteSweLogs", "Effect": "Allow", "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
   "Resource": "arn:aws:logs:$REGION:$ACCOUNT:log-group:/swe/*:*"}]}
JSON
cat >"$SWE_TMP/task-exec.json" <<JSON
{"Version": "2012-10-17", "Statement": [
  {"Sid": "EcsExec", "Effect": "Allow", "Action": ["ssmmessages:CreateControlChannel",
   "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"],
   "Resource": "*"}]}
JSON

ensure_role() { # name trust-file description
  local found
  found=$(role_arn "$1") || die "cannot list IAM roles"
  if [ -n "$found" ]; then
    aws iam update-assume-role-policy --role-name "$1" --policy-document "file://$2"
  else
    aws iam create-role --role-name "$1" --assume-role-policy-document "file://$2" \
      --description "$3" --tags Key=Project,Value="$PROJECT" >/dev/null
  fi
}
ensure_role swe-ecs-execution "$SWE_TMP/trust-execution.json" "ECS pulls images, writes logs, reads /swe/* (SWE)"
aws iam attach-role-policy --role-name swe-ecs-execution \
  --policy-arn arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy
aws iam put-role-policy --role-name swe-ecs-execution --policy-name swe-parameters-and-logs \
  --policy-document "file://$SWE_TMP/execution-extra.json"
ok "role swe-ecs-execution"
ensure_role swe-ecs-task "$SWE_TMP/trust-task.json" "SWE tasks: ECS Exec only"
aws iam put-role-policy --role-name swe-ecs-task --policy-name swe-ecs-exec \
  --policy-document "file://$SWE_TMP/task-exec.json"
ok "role swe-ecs-task"

# --- service-linked roles (made on first use, but only with iam:CreateServiceLinkedRole) -------
for pair in AWSServiceRoleForECS:ecs.amazonaws.com \
  AWSServiceRoleForElasticLoadBalancing:elasticloadbalancing.amazonaws.com \
  AWSServiceRoleForRDS:rds.amazonaws.com; do
  name=${pair%%:*}
  found=$(role_arn "$name") || die "cannot list IAM roles"
  if [ -z "$found" ]; then
    aws iam create-service-linked-role --aws-service-name "${pair#*:}" >/dev/null
    ok "service-linked role $name created"
  else
    ok "service-linked role $name exists"
  fi
done

cat <<EOF

Done. Next, as the deploy user (its access key is set up by you, not by this script):
  aws configure --profile sw26a2a        # $DEPLOY_USER's key, region ap-northeast-2, output json
  export AWS_PROFILE=sw26a2a
  infra/aws/10_network.sh   (then 20_secrets, 30_data, 40_registry, 50_cluster, 60_edge,
                             build_push, deploy, smoke: see infra/aws/README.md)
Recommended in the console as root: a monthly budget alert, and a CloudFront quota increase of
"Response timeout per origin" to 180 s (Service Quotas, us-east-1) for long chats.
EOF
