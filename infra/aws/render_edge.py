#!/usr/bin/env python3
"""The edge layout in one place: the ALB's target groups and listener rules, and the CloudFront
distribution in front of it. 60_edge.sh applies what this writes; it makes no AWS call itself.
Standard library only.

CloudFront is the HTTPS front of the backend only. The screens are on Vercel and call it server to
server; everything else (the home included) runs in AWS and talks over Cloud Map names.
  /hub/*  /studio/*  /collector/*   core: Hub 8400, Studio 8500, Collector 8200 (prefix dropped,
                                    x-swe-edge: 1 added by the CloudFront Function swe-edge)
  /gateway/*                        home: the Device Gateway 8100, GET /devices only (swe-edge)
  /agents/*                         runtime 18700: cards and A2A of Studio agents (prefix kept)
  anything else                     404 from the CloudFront Function swe-not-found (no website here)
Each origin is the same ALB with its own X-Swe-App header; every ALB rule also requires the secret
X-Origin-Verify header (SSM /swe/edge/origin_verify), and the ALB accepts only CloudFront's
addresses (security group). Without both the ALB answers 403.

  render_edge.py target-groups
  render_edge.py priorities
  render_edge.py rules --listener ARN --tg NAME=ARN... [--existing PRIORITY=RULE_ARN...] --out DIR
  render_edge.py distribution --alb-dns DNS --caller-ref REF --fn NAME=ARN... --policy NAME=ID...
                 --out FILE
`rules` and `distribution` read the origin secret from stdin.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class TargetGroup:
    name: str
    port: int
    health_path: str
    matcher: str = "200"


@dataclass(frozen=True)
class Route:
    app: str  # X-Swe-App: which origin, which ALB rule
    pattern: str  # CloudFront path pattern
    target_group: str
    priority: int  # ALB rule
    alb_path: str | None = None  # extra ALB path condition


TARGET_GROUPS = (
    TargetGroup("swe-hub", 8400, "/health"),
    TargetGroup("swe-studio", 8500, "/health"),
    TargetGroup("swe-collector", 8200, "/health"),
    TargetGroup("swe-gateway", 8100, "/health"),  # the home's Device Gateway
    TargetGroup("swe-runtime", 18700, "/health", matcher="200,401"),  # 401: alive, wants its token
)

ROUTES = (
    Route("hub", "/hub/*", "swe-hub", 10),
    Route("studio", "/studio/*", "swe-studio", 20),
    Route("collector", "/collector/*", "swe-collector", 30),
    Route("gateway", "/gateway/*", "swe-gateway", 40),
    Route("agents", "/agents/*", "swe-runtime", 60, alb_path="/agents/*"),
)

ALL_METHODS = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
ORIGIN_READ_TIMEOUT = 60  # seconds; the default quota's maximum (180 after a quota increase)


def _pairs(items: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep or not value:
            sys.exit(f"render_edge.py: {what} must be NAME=VALUE, got {item!r}")
        out[key] = value
    return out


def _secret() -> str:
    secret = sys.stdin.read().strip()
    if len(secret) < 32:
        sys.exit("render_edge.py: the origin secret (stdin) is missing or too short")
    return secret


def _write(path: str, data: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # it holds the secret
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)


def rules(listener: str, groups: dict[str, str], existing: dict[str, str], out: str) -> None:
    secret = _secret()
    for route in ROUTES:
        if route.target_group not in groups:
            sys.exit(f"render_edge.py: no ARN for target group {route.target_group}")
        conditions = [
            {
                "Field": "http-header",
                "HttpHeaderConfig": {"HttpHeaderName": "X-Origin-Verify", "Values": [secret]},
            },
            {
                "Field": "http-header",
                "HttpHeaderConfig": {"HttpHeaderName": "X-Swe-App", "Values": [route.app]},
            },
        ]
        if route.alb_path:
            conditions.append(
                {"Field": "path-pattern", "PathPatternConfig": {"Values": [route.alb_path]}}
            )
        actions = [{"Type": "forward", "TargetGroupArn": groups[route.target_group]}]
        rule_arn = existing.get(str(route.priority))
        if rule_arn:
            payload = {"RuleArn": rule_arn, "Conditions": conditions, "Actions": actions}
            _write(os.path.join(out, f"{route.priority}.modify.json"), payload)
        else:
            payload = {
                "ListenerArn": listener,
                "Priority": route.priority,
                "Conditions": conditions,
                "Actions": actions,
                "Tags": [
                    {"Key": "Project", "Value": "swe"},
                    {"Key": "Name", "Value": f"swe-{route.app}"},
                ],
            }
            _write(os.path.join(out, f"{route.priority}.create.json"), payload)


def _behavior(route: Route | None, fns: dict[str, str], policies: dict[str, str]) -> dict:
    """A cache behaviour; None: the default one (404 for everything)."""
    if route is None:
        origin, cache, request_policy, fn = "alb-hub", policies["disabled"], None, fns["not_found"]
    else:  # APIs: Authorization is part of the key (so it reaches the origin), TTL 0
        origin, cache = f"alb-{route.app}", policies["api"]
        request_policy, fn = policies["all_viewer_no_host"], fns["edge"]
    behavior = {
        "TargetOriginId": origin,
        "ViewerProtocolPolicy": "https-only",
        "AllowedMethods": {
            "Quantity": len(ALL_METHODS),
            "Items": ALL_METHODS,
            "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]},
        },
        "Compress": True,
        "CachePolicyId": cache,
        "SmoothStreaming": False,
        "FieldLevelEncryptionId": "",
        "TrustedSigners": {"Enabled": False, "Quantity": 0},
        "TrustedKeyGroups": {"Enabled": False, "Quantity": 0},
        "LambdaFunctionAssociations": {"Quantity": 0},
        "FunctionAssociations": {
            "Quantity": 1,
            "Items": [{"FunctionARN": fn, "EventType": "viewer-request"}],
        },
    }
    if request_policy:
        behavior["OriginRequestPolicyId"] = request_policy
    if route is not None:
        behavior = {"PathPattern": route.pattern, **behavior}
    return behavior


def distribution(
    alb_dns: str, caller_ref: str, fns: dict[str, str], policies: dict[str, str]
) -> dict:
    secret = _secret()
    for name in ("edge", "not_found"):
        if name not in fns:
            sys.exit(f"render_edge.py: --fn {name}=ARN is missing")
    for name in ("api", "disabled", "all_viewer_no_host"):
        if name not in policies:
            sys.exit(f"render_edge.py: --policy {name}=ID is missing")
    origins = [
        {
            "Id": f"alb-{route.app}",
            "DomainName": alb_dns,
            "OriginPath": "",
            "CustomHeaders": {
                "Quantity": 2,
                "Items": [
                    {"HeaderName": "X-Origin-Verify", "HeaderValue": secret},
                    {"HeaderName": "X-Swe-App", "HeaderValue": route.app},
                ],
            },
            "CustomOriginConfig": {
                "HTTPPort": 80,
                "HTTPSPort": 443,
                "OriginProtocolPolicy": "http-only",  # the ALB has no certificate (no own domain)
                "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]},
                "OriginReadTimeout": ORIGIN_READ_TIMEOUT,
                "OriginKeepaliveTimeout": 30,
            },
            "ConnectionAttempts": 3,
            "ConnectionTimeout": 10,
            "OriginShield": {"Enabled": False},
        }
        for route in ROUTES
    ]
    behaviors = [_behavior(route, fns, policies) for route in ROUTES]
    return {
        "CallerReference": caller_ref,
        "Comment": "swe-backend",
        "Enabled": True,
        "Aliases": {"Quantity": 0},
        "DefaultRootObject": "",
        "Origins": {"Quantity": len(origins), "Items": origins},
        "OriginGroups": {"Quantity": 0},
        "DefaultCacheBehavior": _behavior(None, fns, policies),
        "CacheBehaviors": {"Quantity": len(behaviors), "Items": behaviors},
        "CustomErrorResponses": {"Quantity": 0},
        "PriceClass": "PriceClass_200",  # includes the Seoul edge
        "ViewerCertificate": {
            "CloudFrontDefaultCertificate": True,
            "MinimumProtocolVersion": "TLSv1",
        },
        "Restrictions": {"GeoRestriction": {"RestrictionType": "none", "Quantity": 0}},
        "WebACLId": "",
        "HttpVersion": "http2and3",
        "IsIPV6Enabled": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("target-groups")
    sub.add_parser("priorities")
    r = sub.add_parser("rules")
    r.add_argument("--listener", required=True)
    r.add_argument("--tg", action="append")
    r.add_argument("--existing", action="append")
    r.add_argument("--out", required=True)
    d = sub.add_parser("distribution")
    d.add_argument("--alb-dns", required=True)
    d.add_argument("--caller-ref", required=True)
    d.add_argument("--fn", action="append")
    d.add_argument("--policy", action="append")
    d.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.cmd == "target-groups":
        for tg in TARGET_GROUPS:
            print(tg.name, tg.port, tg.health_path, tg.matcher)
    elif args.cmd == "priorities":
        print(" ".join(str(route.priority) for route in ROUTES))
    elif args.cmd == "rules":
        existing = _pairs(args.existing, "--existing")
        rules(args.listener, _pairs(args.tg, "--tg"), existing, args.out)
    else:
        fns, policies = _pairs(args.fn, "--fn"), _pairs(args.policy, "--policy")
        _write(args.out, distribution(args.alb_dns, args.caller_ref, fns, policies))


if __name__ == "__main__":
    main()
