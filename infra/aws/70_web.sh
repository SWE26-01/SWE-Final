#!/usr/bin/env bash
# The screens on their own domain (render_edge.py WEB_DOMAIN, a2alite.site): an ACM certificate in
# us-east-1 for the domain, www and cloud, checked through the domain's Route 53 zone; the CloudFront
# distribution swe-web in front of the ALB (X-Swe-App: web; 60_edge.sh's host rules pick Agent Cloud
# or the smart home app); and the zone's records for the three names, aliases of that distribution.
#
#   infra/aws/70_web.sh          after 60_edge.sh and deploy.sh web; safe to run again
#
# Needs: the domain's name servers at its registrar set to the zone's (the certificate is checked
# through public DNS), and acm:* in us-east-1 for the deploy user (deploy-policy.json, 00_bootstrap.sh).
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile
tmpdir

NAMES=$(python3 "$INFRA/render_edge.py" web-names)
DOMAIN=${NAMES%% *}
ZONE=$(q route53 list-hosted-zones-by-name --dns-name "$DOMAIN" \
  --query "HostedZones[?Name=='$DOMAIN.'] | [0].Id")
[ -n "$ZONE" ] || die "no Route 53 zone $DOMAIN (create it and point the registrar's name servers at it)"
ALB=$(alb_arn)
[ -n "$ALB" ] || die "no swe-alb: run 60_edge.sh first"
ALB_DNS=$(q elbv2 describe-load-balancers --load-balancer-arns "$ALB" --query 'LoadBalancers[0].DNSName')
secret=$(param_value /swe/edge/origin_verify) || die "cannot read /swe/edge/origin_verify"

say "certificate for $NAMES (us-east-1)"
CERT=$(q acm list-certificates --region us-east-1 --certificate-statuses PENDING_VALIDATION ISSUED \
  --query "CertificateSummaryList[?DomainName=='$DOMAIN'] | [0].CertificateArn")
if [ -z "$CERT" ]; then
  # shellcheck disable=SC2086 # the other names, one argument each
  CERT=$(q acm request-certificate --region us-east-1 --domain-name "$DOMAIN" \
    --subject-alternative-names ${NAMES#* } --validation-method DNS \
    --tags Key=Project,Value="$PROJECT" --query CertificateArn)
fi
records=""
for _ in $(seq 1 30); do # the check records appear a few seconds after the request
  records=$(q acm describe-certificate --region us-east-1 --certificate-arn "$CERT" \
    --query 'Certificate.DomainValidationOptions[].ResourceRecord.[Name,Value]')
  [ -n "$records" ] && break
  sleep 2
done
[ -n "$records" ] || die "the certificate gave no DNS check records"
printf '%s\n' "$records" | python3 -c '
import json, sys
seen, changes = set(), []
for line in sys.stdin:
    name, value = line.split()
    if name in seen:
        continue
    seen.add(name)
    changes.append({"Action": "UPSERT", "ResourceRecordSet": {"Name": name, "Type": "CNAME",
                    "TTL": 300, "ResourceRecords": [{"Value": value}]}})
json.dump({"Comment": "ACM DNS check", "Changes": changes}, open(sys.argv[1], "w"))
' "$SWE_TMP/check.json"
aws route53 change-resource-record-sets --hosted-zone-id "$ZONE" --change-batch "file://$SWE_TMP/check.json" >/dev/null
if [ "$(q acm describe-certificate --region us-east-1 --certificate-arn "$CERT" --query Certificate.Status)" != ISSUED ]; then
  say "waiting for the certificate (minutes once public DNS reaches the zone)"
  aws acm wait certificate-validated --region us-east-1 --certificate-arn "$CERT"
fi
ok "certificate $CERT"

say "CloudFront function swe-web-www"
config='{"Comment": "SWE screens: www moves to the bare domain", "Runtime": "cloudfront-js-2.0"}'
found=$(q cloudfront list-functions --query "FunctionList.Items[?Name=='swe-web-www'] | [0].Name")
if [ -z "$found" ]; then
  etag=$(q cloudfront create-function --name swe-web-www --function-config "$config" \
    --function-code "fileb://$INFRA/edge/web-www.js" --query ETag)
else
  etag=$(q cloudfront describe-function --name swe-web-www --stage DEVELOPMENT --query ETag)
  etag=$(q cloudfront update-function --name swe-web-www --if-match "$etag" --function-config "$config" \
    --function-code "fileb://$INFRA/edge/web-www.js" --query ETag)
fi
aws cloudfront publish-function --name swe-web-www --if-match "$etag" >/dev/null
WWW_FN=$(q cloudfront describe-function --name swe-web-www --stage LIVE \
  --query FunctionSummary.FunctionMetadata.FunctionARN)
ok "swe-web-www"

managed_cache() { q cloudfront list-cache-policies --type managed --query "CachePolicyList.Items[?CachePolicy.CachePolicyConfig.Name=='$1'] | [0].CachePolicy.Id"; }
managed_request() { q cloudfront list-origin-request-policies --type managed --query "OriginRequestPolicyList.Items[?OriginRequestPolicy.OriginRequestPolicyConfig.Name=='$1'] | [0].OriginRequestPolicy.Id"; }
DISABLED=$(managed_cache Managed-CachingDisabled)
ALL_VIEWER=$(managed_request Managed-AllViewerAndCloudFrontHeaders-2022-06)
DISABLED=${DISABLED:-4135ea2d-6df8-44a3-9df3-4b5a84be39ad}
ALL_VIEWER=${ALL_VIEWER:-33f36d7e-f396-46d9-90e0-52428a34d9dc}

say "CloudFront distribution (comment swe-web)"
DIST=$(q cloudfront list-distributions --query "DistributionList.Items[?Comment=='swe-web'] | [0].Id")
render() { # caller reference
  printf '%s' "$secret" | python3 "$INFRA/render_edge.py" web-distribution --alb-dns "$ALB_DNS" \
    --caller-ref "$1" --cert "$CERT" --fn "www=$WWW_FN" --policy "disabled=$DISABLED" \
    --policy "all_viewer=$ALL_VIEWER" --out "$SWE_TMP/web.json"
}
if [ -z "$DIST" ]; then
  render "swe-web-$(date +%s)"
  DIST=$(q cloudfront create-distribution --distribution-config "file://$SWE_TMP/web.json" --query Distribution.Id)
  aws cloudfront tag-resource --resource "arn:aws:cloudfront::$(account_id):distribution/$DIST" \
    --tags "Items=[{Key=Project,Value=$PROJECT}]" >/dev/null
else
  aws cloudfront get-distribution-config --id "$DIST" >"$SWE_TMP/current.json"
  etag=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["ETag"])' "$SWE_TMP/current.json")
  caller=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["DistributionConfig"]["CallerReference"])' "$SWE_TMP/current.json")
  render "$caller"
  aws cloudfront update-distribution --id "$DIST" --if-match "$etag" \
    --distribution-config "file://$SWE_TMP/web.json" >/dev/null
fi
rm -f "$SWE_TMP/web.json" "$SWE_TMP/current.json" # they hold the origin secret
WEB_CF=$(q cloudfront get-distribution --id "$DIST" --query Distribution.DomainName)
ok "swe-web $DIST ($WEB_CF)"

say "records for $NAMES -> $WEB_CF"
aws route53 list-resource-record-sets --hosted-zone-id "$ZONE" --output json \
  --query 'ResourceRecordSets[?Type==`CNAME`]' >"$SWE_TMP/records.json"
python3 -c '
import json, sys
names = {n + "." for n in sys.argv[3].split()}
target = sys.argv[2] + "."
changes = []
for r in json.load(open(sys.argv[1])):  # a CNAME on one of the names (e.g. to Vercel) gives way
    if r["Name"] in names:
        changes.append({"Action": "DELETE", "ResourceRecordSet": r})
for name in sorted(names):
    for kind in ("A", "AAAA"):
        changes.append({"Action": "UPSERT", "ResourceRecordSet": {"Name": name, "Type": kind,
            "AliasTarget": {"HostedZoneId": "Z2FDTNDATAQYW2", "DNSName": target,
                            "EvaluateTargetHealth": False}}})
json.dump({"Comment": "the screens on CloudFront swe-web", "Changes": changes}, open(sys.argv[4], "w"))
' "$SWE_TMP/records.json" "$WEB_CF" "$NAMES" "$SWE_TMP/alias.json"
aws route53 change-resource-record-sets --hosted-zone-id "$ZONE" --change-batch "file://$SWE_TMP/alias.json" >/dev/null
ok "records"

say "waiting until swe-web is deployed (a few minutes)"
aws cloudfront wait distribution-deployed --id "$DIST"
ok "deployed"
cat >&2 <<EOF

The screens: https://$DOMAIN/home (smart home app) and https://cloud.$DOMAIN (Agent Cloud).
next: infra/aws/smoke.sh
EOF
