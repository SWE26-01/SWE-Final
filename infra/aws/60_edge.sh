#!/usr/bin/env bash
# The public edge (layout: render_edge.py): ALB swe-alb (HTTP :80, idle 200 s, default 403) with
# target groups and rules that require the secret X-Origin-Verify header, and a CloudFront
# distribution (default certificate, HTTPS) in front of it:
#   /hub/* /studio/* /collector/*  core (prefix dropped, x-swe-edge: 1)
#   /gateway/*  the home's Device Gateway, GET /devices only    /agents/*  the runtime's cards and A2A
#   anything else  404 (CloudFront Functions swe-edge and swe-not-found)
# APIs use the cache policy swe-api (TTL 0-1 s, Authorization and all query strings in the key, so
# nothing is shared between callers); the origin read timeout is 60 s.
# Writes https://<distribution>.cloudfront.net to SSM /swe/edge/cloud_url and prints it.
# Safe to re-run (also after stop.sh --edge deleted the ALB). --wait waits until CloudFront has
# deployed the change (5-15 minutes); smoke.sh waits for it too.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
wait_deployed=0
case "${1:-}" in
  "") ;;
  --wait) wait_deployed=1 ;;
  *) die "usage: infra/aws/60_edge.sh [--wait]" ;;
esac
tmpdir

VPC=$(vpc_id)
[ -n "$VPC" ] || die "no swe-vpc: run 10_network.sh first"
SUBNETS=$(subnet_ids) || die "no subnets: run 10_network.sh first"
ALB_SG=$(sg_id swe-alb)
[ -n "$ALB_SG" ] || die "no swe-alb security group: run 10_network.sh first"
param_exists /swe/edge/origin_verify || die "no /swe/edge/origin_verify: run 20_secrets.sh first"
secret=$(param_value /swe/edge/origin_verify) || die "cannot read /swe/edge/origin_verify"

say "target groups"
groups=$(python3 "$INFRA/render_edge.py" target-groups)
tg_args=""
while read -r name port path matcher; do
  [ -n "$name" ] || continue
  health="--health-check-protocol HTTP --health-check-path $path --health-check-port traffic-port"
  health="$health --health-check-interval-seconds 15 --health-check-timeout-seconds 5"
  health="$health --healthy-threshold-count 2 --unhealthy-threshold-count 3"
  arn=$(tg_arn "$name")
  if [ -z "$arn" ]; then
    # shellcheck disable=SC2086 # $health is a list of options
    arn=$(q elbv2 create-target-group --name "$name" --protocol HTTP --port "$port" --vpc-id "$VPC" \
      --target-type ip $health --matcher "{\"HttpCode\": \"$matcher\"}" \
      --tags Key=Project,Value="$PROJECT" Key=Name,Value="$name" --query 'TargetGroups[0].TargetGroupArn')
  else
    # shellcheck disable=SC2086
    aws elbv2 modify-target-group --target-group-arn "$arn" $health \
      --matcher "{\"HttpCode\": \"$matcher\"}" >/dev/null
  fi
  aws elbv2 modify-target-group-attributes --target-group-arn "$arn" \
    --attributes Key=deregistration_delay.timeout_seconds,Value=10 >/dev/null
  tg_args="$tg_args --tg $name=$arn"
  ok "$name :$port (health $path, $matcher)"
done <<EOF
$groups
EOF

say "load balancer swe-alb"
ALB=$(alb_arn)
if [ -z "$ALB" ]; then
  ALB=$(q elbv2 create-load-balancer --name swe-alb --type application --scheme internet-facing \
    --ip-address-type ipv4 --subnets "${SUBNETS%,*}" "${SUBNETS#*,}" --security-groups "$ALB_SG" \
    --tags Key=Project,Value="$PROJECT" Key=Name,Value=swe-alb --query 'LoadBalancers[0].LoadBalancerArn')
fi
aws elbv2 wait load-balancer-available --load-balancer-arns "$ALB"
aws elbv2 modify-load-balancer-attributes --load-balancer-arn "$ALB" --attributes \
  Key=idle_timeout.timeout_seconds,Value=200 \
  Key=routing.http.drop_invalid_header_fields.enabled,Value=true >/dev/null
ALB_DNS=$(q elbv2 describe-load-balancers --load-balancer-arns "$ALB" --query 'LoadBalancers[0].DNSName')
ok "swe-alb $ALB_DNS"

forbidden='[{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "403", "ContentType": "text/plain", "MessageBody": "forbidden"}}]'
# shellcheck disable=SC2016 # backticks are JMESPath literals
LISTENER=$(q elbv2 describe-listeners --load-balancer-arn "$ALB" --query 'Listeners[?Port==`80`] | [0].ListenerArn')
if [ -z "$LISTENER" ]; then
  LISTENER=$(q elbv2 create-listener --load-balancer-arn "$ALB" --protocol HTTP --port 80 \
    --default-actions "$forbidden" --tags Key=Project,Value="$PROJECT" --query 'Listeners[0].ListenerArn')
else
  aws elbv2 modify-listener --listener-arn "$LISTENER" --default-actions "$forbidden" >/dev/null
fi
ok "listener :80 (default 403)"

wanted=" $(python3 "$INFRA/render_edge.py" priorities) "
existing=""
# shellcheck disable=SC2016
current=$(q elbv2 describe-rules --listener-arn "$LISTENER" --query 'Rules[?IsDefault==`false`].[Priority,RuleArn]')
while read -r priority rule; do
  [ -n "$priority" ] || continue
  case $wanted in
    *" $priority "*) existing="$existing --existing $priority=$rule" ;;
    *)
      aws elbv2 delete-rule --rule-arn "$rule"
      ok "rule $priority removed (not in the layout any more)"
      ;;
  esac
done <<EOF
$current
EOF
mkdir "$SWE_TMP/rules"
# shellcheck disable=SC2086 # ARNs have no spaces
printf '%s' "$secret" | python3 "$INFRA/render_edge.py" rules --listener "$LISTENER" $tg_args $existing \
  --out "$SWE_TMP/rules"
for payload in "$SWE_TMP"/rules/*.json; do
  case $payload in
    *.create.json) aws elbv2 create-rule --cli-input-json "file://$payload" >/dev/null ;;
    *.modify.json) aws elbv2 modify-rule --cli-input-json "file://$payload" >/dev/null ;;
  esac
  rm -f "$payload"
  ok "rule $(basename "$payload" .json)"
done

say "CloudFront functions"
publish_function() { # name file comment -> ARN of the published (LIVE) function
  local name=$1 file=$2 config etag found
  config="{\"Comment\": \"$3\", \"Runtime\": \"cloudfront-js-2.0\"}"
  found=$(q cloudfront list-functions --query "FunctionList.Items[?Name=='$name'] | [0].Name") || return 1
  if [ -z "$found" ]; then
    etag=$(q cloudfront create-function --name "$name" --function-config "$config" \
      --function-code "fileb://$file" --query ETag) || return 1
  else
    etag=$(q cloudfront describe-function --name "$name" --stage DEVELOPMENT --query ETag) || return 1
    etag=$(q cloudfront update-function --name "$name" --if-match "$etag" --function-config "$config" \
      --function-code "fileb://$file" --query ETag) || return 1
  fi
  aws cloudfront publish-function --name "$name" --if-match "$etag" >/dev/null || return 1
  q cloudfront describe-function --name "$name" --stage LIVE --query FunctionSummary.FunctionMetadata.FunctionARN
}
EDGE_FN=$(publish_function swe-edge "$INFRA/edge/edge.js" "SWE: API paths only; drop /hub /studio /collector, x-swe-edge")
ok "swe-edge"
NOT_FOUND_FN=$(publish_function swe-not-found "$INFRA/edge/not-found.js" "SWE: 404 for paths without a service")
ok "swe-not-found"

say "cache policy swe-api"
cat >"$SWE_TMP/cache.json" <<'JSON'
{"Name": "swe-api", "Comment": "SWE APIs: per caller (Authorization) and query, practically uncached",
 "MinTTL": 0, "DefaultTTL": 0, "MaxTTL": 1,
 "ParametersInCacheKeyAndForwardedToOrigin": {
   "EnableAcceptEncodingGzip": true, "EnableAcceptEncodingBrotli": true,
   "HeadersConfig": {"HeaderBehavior": "whitelist", "Headers": {"Quantity": 1, "Items": ["Authorization"]}},
   "CookiesConfig": {"CookieBehavior": "none"},
   "QueryStringsConfig": {"QueryStringBehavior": "all"}}}
JSON
API_POLICY=$(q cloudfront list-cache-policies --type custom \
  --query "CachePolicyList.Items[?CachePolicy.CachePolicyConfig.Name=='swe-api'] | [0].CachePolicy.Id")
if [ -z "$API_POLICY" ]; then
  API_POLICY=$(q cloudfront create-cache-policy --cache-policy-config "file://$SWE_TMP/cache.json" --query CachePolicy.Id)
else
  etag=$(q cloudfront get-cache-policy-config --id "$API_POLICY" --query ETag)
  aws cloudfront update-cache-policy --id "$API_POLICY" --if-match "$etag" \
    --cache-policy-config "file://$SWE_TMP/cache.json" >/dev/null
fi
ok "swe-api $API_POLICY"

managed_cache() { q cloudfront list-cache-policies --type managed --query "CachePolicyList.Items[?CachePolicy.CachePolicyConfig.Name=='$1'] | [0].CachePolicy.Id"; }
managed_request() { q cloudfront list-origin-request-policies --type managed --query "OriginRequestPolicyList.Items[?OriginRequestPolicy.OriginRequestPolicyConfig.Name=='$1'] | [0].OriginRequestPolicy.Id"; }
DISABLED=$(managed_cache Managed-CachingDisabled)
NO_HOST=$(managed_request Managed-AllViewerExceptHostHeader)
# The managed policies' well-known ids, in case the names ever change.
DISABLED=${DISABLED:-4135ea2d-6df8-44a3-9df3-4b5a84be39ad}
NO_HOST=${NO_HOST:-b689b0a8-53d0-40ab-baf2-68738e2966ac}

say "CloudFront distribution (comment swe-backend)"
DIST=$(distribution_id)
etag=""
if [ -z "$DIST" ]; then
  caller="swe-backend-$(date +%s)"
else
  aws cloudfront get-distribution-config --id "$DIST" --output json >"$SWE_TMP/current.json"
  caller=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["DistributionConfig"]["CallerReference"])' "$SWE_TMP/current.json")
  etag=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["ETag"])' "$SWE_TMP/current.json")
  rm -f "$SWE_TMP/current.json"
fi
printf '%s' "$secret" | python3 "$INFRA/render_edge.py" distribution --alb-dns "$ALB_DNS" --caller-ref "$caller" \
  --fn edge="$EDGE_FN" --fn not_found="$NOT_FOUND_FN" --policy api="$API_POLICY" \
  --policy disabled="$DISABLED" --policy all_viewer_no_host="$NO_HOST" --out "$SWE_TMP/distribution.json"
if [ -z "$DIST" ]; then
  python3 - "$SWE_TMP/distribution.json" "$PROJECT" <<'PY'
import json, sys
path, project = sys.argv[1], sys.argv[2]
config = json.load(open(path))
with open(path, "w") as f:
    json.dump({"DistributionConfig": config, "Tags": {"Items": [{"Key": "Project", "Value": project}]}}, f)
PY
  DIST=$(q cloudfront create-distribution-with-tags \
    --distribution-config-with-tags "file://$SWE_TMP/distribution.json" --query Distribution.Id)
else
  aws cloudfront update-distribution --id "$DIST" --if-match "$etag" \
    --distribution-config "file://$SWE_TMP/distribution.json" >/dev/null
fi
rm -f "$SWE_TMP/distribution.json"
unset secret
DOMAIN=$(q cloudfront get-distribution --id "$DIST" --query Distribution.DomainName)
CLOUD_URL="https://$DOMAIN"
printf '{"Name": "/swe/edge/cloud_url", "Value": "%s", "Type": "String", "Overwrite": true}' "$CLOUD_URL" \
  >"$SWE_TMP/cloud_url.json"
aws ssm put-parameter --cli-input-json "file://$SWE_TMP/cloud_url.json" >/dev/null
aws ssm add-tags-to-resource --resource-type Parameter --resource-id /swe/edge/cloud_url \
  --tags Key=Project,Value="$PROJECT"
ok "distribution $DIST ($(q cloudfront get-distribution --id "$DIST" --query Distribution.Status))"

if [ "$wait_deployed" = 1 ]; then
  say "waiting for CloudFront to deploy (5-15 minutes)"
  aws cloudfront wait distribution-deployed --id "$DIST"
fi

cat <<EOF

CLOUD_URL=$CLOUD_URL      (also in SSM /swe/edge/cloud_url)
Vercel projects (infra/aws/README.md): HUB_URL=$CLOUD_URL/hub  STUDIO_URL=$CLOUD_URL/studio
  COLLECTOR_URL=$CLOUD_URL/collector  GATEWAY_URL=$CLOUD_URL/gateway
CloudFront needs 5-15 minutes to deploy a change.
next: infra/aws/build_push.sh, then infra/aws/deploy.sh (the runtime advertises this URL)
EOF
