#!/usr/bin/env python3
"""services.json -> ECS request payloads (deploy.sh sends them; this makes no AWS call). Standard
library only, so the integrator's system python3 runs it.

For each service it writes into --out:
  <service>.taskdef.json  register-task-definition --cli-input-json
  <service>.create.json   create-service --cli-input-json (the service does not exist yet)
  <service>.update.json   update-service --cli-input-json (it does)
The services' taskDefinition is the family, i.e. its newest revision: register first.

  render_taskdefs.py --spec services.json --out DIR --account ID --region REGION --tag TAG
      --db-host HOST --cloud-url URL --subnets A,B --sg NAME=ID... --execution-role ARN
      --task-role ARN --ssm-names FILE --tg NAME=ARN... --registry NAME=ARN...
      [--extra NAME]... [--only SERVICE]...
--ssm-names is a file with one /swe/env/<NAME> per line (the parameters that exist).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

PLACEHOLDER = re.compile(r"\$\{([A-Z_]+)\}")
CLUSTER = "swe"
TAGS = [{"key": "Project", "value": "swe"}]


def fail(message: str) -> None:
    sys.exit(f"render_taskdefs.py: {message}")


def pairs(items: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep or not value:
            fail(f"{what} must be NAME=VALUE, got {item!r}")
        out[key] = value
    return out


class Renderer:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.values = {"DB_HOST": args.db_host, "CLOUD_URL": args.cloud_url.rstrip("/")}
        self.security_groups = pairs(args.sg, "--sg")
        self.target_groups = pairs(args.tg, "--tg")
        self.registries = pairs(args.registry, "--registry")
        with open(args.ssm_names, encoding="utf-8") as f:
            names = [line.strip() for line in f if line.strip()]
        self.ssm = sorted(n.removeprefix("/swe/env/") for n in names if n.startswith("/swe/env/"))
        self.extras = set(args.extra or [])

    def fill(self, text: str) -> str:
        def one(m: re.Match[str]) -> str:
            value = self.values.get(m.group(1))
            if not value:
                option = "--" + m.group(1).lower().replace("_", "-")
                fail(f"no value for ${{{m.group(1)}}} (pass {option})")
            return value

        return PLACEHOLDER.sub(one, text)

    def image(self, spec: str) -> str:
        if spec.startswith("ecr:"):
            a = self.args
            return f"{a.account}.dkr.ecr.{a.region}.amazonaws.com/swe/{spec[4:]}:{a.tag}"
        return spec

    def param_arn(self, name: str) -> str:
        return f"arn:aws:ssm:{self.args.region}:{self.args.account}:parameter/swe/env/{name}"

    def secrets(self, container: dict, env_names: set[str]) -> list[dict]:
        chosen: dict[str, str] = {}  # env name -> parameter name
        mode = container.get("secrets", "none")
        if mode == "all":
            excluded = set(container.get("secrets_exclude", []))
            chosen.update({n: n for n in self.ssm if n not in excluded})
        elif mode != "none":
            fail(f"{container['name']}: secrets must be 'all' or 'none'")
        for env_name, param in container.get("secret_map", {}).items():
            if param not in self.ssm:
                fail(
                    f"{container['name']} needs /swe/env/{param}: run 20_secrets.sh with it in .env"
                )
            chosen[env_name] = param
        for env_name, param in container.get("secret_map_optional", {}).items():
            if param in self.ssm:
                chosen[env_name] = param
        # ECS refuses a name that is both an environment variable and a secret: env wins.
        return [
            {"name": env_name, "valueFrom": self.param_arn(param)}
            for env_name, param in sorted(chosen.items())
            if env_name not in env_names
        ]

    def container(self, service: str, spec: dict) -> dict:
        environment = {k: self.fill(v) for k, v in spec.get("environment", {}).items()}
        out = {
            "name": spec["name"],
            "image": self.image(spec["image"]),
            "essential": spec.get("essential", True),
            "portMappings": [
                {"name": f"{spec['name']}-{p}", "containerPort": p, "protocol": "tcp"}
                for p in spec.get("ports", [])
            ],
            "environment": [{"name": k, "value": v} for k, v in sorted(environment.items())],
            "secrets": self.secrets(spec, set(environment)),
            "logConfiguration": {
                "logDriver": "awslogs",
                "options": {
                    "awslogs-group": f"/swe/{service}",
                    "awslogs-region": self.args.region,
                    "awslogs-stream-prefix": service,
                },
            },
            "linuxParameters": {"initProcessEnabled": True},  # ECS Exec
        }
        if "command" in spec:
            out["command"] = spec["command"]
        if "health" in spec:
            out["healthCheck"] = {
                "command": ["CMD-SHELL", spec["health"]],
                "interval": 30,
                "timeout": 5,
                "retries": 3,
                "startPeriod": 60,
            }
        return out

    def render(self, service: str, spec: dict) -> tuple[dict, dict, dict]:
        containers = [
            c for c in spec["containers"] if "extra" not in c or c["extra"] in self.extras
        ]
        size = {"cpu": spec["cpu"], "memory": spec["memory"]}
        for extra in sorted(self.extras):
            size = spec.get("extra_size", {}).get(extra, size)
        taskdef = {
            "family": spec["family"],
            "networkMode": "awsvpc",
            "requiresCompatibilities": ["FARGATE"],
            "cpu": str(size["cpu"]),
            "memory": str(size["memory"]),
            "runtimePlatform": {
                "cpuArchitecture": spec.get("architecture", "ARM64"),
                "operatingSystemFamily": "LINUX",
            },
            "executionRoleArn": self.args.execution_role,
            "taskRoleArn": self.args.task_role,
            "containerDefinitions": [self.container(service, c) for c in containers],
            "tags": TAGS,
        }
        names = {c["name"] for c in containers}
        balancers = []
        for lb in spec.get("load_balancers", []):
            if lb["target_group"] not in self.target_groups:
                fail(f"{service}: no ARN for target group {lb['target_group']} (run 60_edge.sh)")
            if lb["container"] not in names:
                fail(f"{service}: load balancer names unknown container {lb['container']}")
            balancers.append(
                {
                    "targetGroupArn": self.target_groups[lb["target_group"]],
                    "containerName": lb["container"],
                    "containerPort": lb["port"],
                }
            )
        groups = []
        for name in spec["security_groups"]:
            if name not in self.security_groups:
                fail(f"{service}: no id for security group {name} (run 10_network.sh)")
            groups.append(self.security_groups[name])
        if spec["discovery"] not in self.registries:
            fail(f"{service}: no Cloud Map service {spec['discovery']} (run 50_cluster.sh)")
        common = {
            "taskDefinition": spec["family"],
            "desiredCount": 1,
            "networkConfiguration": {
                "awsvpcConfiguration": {
                    "subnets": self.args.subnets.split(","),
                    "securityGroups": groups,
                    "assignPublicIp": "ENABLED",  # no NAT: images and APIs over the task's own IP
                }
            },
            "loadBalancers": balancers,
            "serviceRegistries": [{"registryArn": self.registries[spec["discovery"]]}],
            "healthCheckGracePeriodSeconds": spec.get("grace", 60),
            "deploymentConfiguration": {
                "minimumHealthyPercent": 0,  # one task: stop the old one, then start the new
                "maximumPercent": 100,
                "deploymentCircuitBreaker": {"enable": True, "rollback": True},
            },
            "enableExecuteCommand": True,
            "enableECSManagedTags": True,
            "propagateTags": "SERVICE",
        }
        create = {
            "cluster": CLUSTER,
            "serviceName": service,
            "launchType": "FARGATE",
            "platformVersion": "LATEST",
            **common,
            "tags": TAGS,
        }
        update = {"cluster": CLUSTER, "service": service, **common, "forceNewDeployment": True}
        return taskdef, create, update


def write(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--spec", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--account", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--db-host", default="")
    p.add_argument("--cloud-url", default="")
    p.add_argument("--subnets", required=True)
    p.add_argument("--sg", action="append")
    p.add_argument("--execution-role", required=True)
    p.add_argument("--task-role", required=True)
    p.add_argument("--ssm-names", required=True)
    p.add_argument("--tg", action="append")
    p.add_argument("--registry", action="append")
    p.add_argument("--extra", action="append")
    p.add_argument("--only", action="append")
    args = p.parse_args()

    with open(args.spec, encoding="utf-8") as f:
        services = json.load(f)["services"]
    unknown = set(args.only or []) - set(services)
    if unknown:
        fail(f"unknown services: {', '.join(sorted(unknown))} (known: {', '.join(services)})")
    renderer = Renderer(args)
    os.makedirs(args.out, exist_ok=True)
    for name, spec in services.items():
        if args.only and name not in args.only:
            continue
        taskdef, create, update = renderer.render(name, spec)
        write(os.path.join(args.out, f"{name}.taskdef.json"), taskdef)
        write(os.path.join(args.out, f"{name}.create.json"), create)
        write(os.path.join(args.out, f"{name}.update.json"), update)
        print(name)


if __name__ == "__main__":
    main()
