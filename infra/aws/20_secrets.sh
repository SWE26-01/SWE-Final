#!/usr/bin/env bash
# The root .env -> SSM SecureString parameters /swe/env/<NAME>; the ECS tasks get them as secrets
# (render_taskdefs.py). Plus cloud-only values under /swe/edge/ (origin_verify: the secret header
# between CloudFront and the ALB). Prints names only, never a value; values go to the CLI through a
# private temp file, not the command line. Safe to re-run (values are overwritten).
#   infra/aws/20_secrets.sh [--prune] [--rotate-edge]
#     --prune        also delete /swe/env/* parameters that .env no longer has
#     --rotate-edge  new origin_verify secret (then run 60_edge.sh)
# Skipped: empty values, CLOUD_URL (the cloud's own address: SSM /swe/edge/cloud_url, 60_edge.sh),
# values pointing at this machine (127.0.0.1, localhost) and unfilled change-me-* placeholders. GOOGLE_OAUTH_CLIENT_ID/SECRET are optional;
# they are also taken from the shell environment when .env lacks them.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

ENV_FILE=${ENV_FILE:-$ROOT/.env}
[ -f "$ENV_FILE" ] || die "no $ENV_FILE: run scripts/setup.sh first"
prune=0
rotate=0
for arg in "$@"; do
  case $arg in
    --prune) prune=1 ;;
    --rotate-edge) rotate=1 ;;
    *) die "usage: infra/aws/20_secrets.sh [--prune] [--rotate-edge]" ;;
  esac
done
tmpdir

say "$ENV_FILE -> SSM /swe/env/*"
python3 - "$ENV_FILE" "$SWE_TMP" "$prune" "$rotate" "$PROJECT" <<'PY'
import json
import os
import re
import secrets
import subprocess
import sys

env_file, tmp, prune, rotate, project = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4] == "1", sys.argv[5]
NOT_HERE = {"CLOUD_URL"}
OPTIONAL = ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET")
NEEDED = ("POSTGRES_PASSWORD", "RUNTIME_TOKEN", "DASHBOARD_TOKEN", "OPENROUTER_API_KEY", "AGENT_TOKEN_ROOT",
          "OPENCLAW_GATEWAY_TOKEN", "HUB_SECRET", "SCENARIO_TOKEN")
LOCAL = re.compile(r"127\.0\.0\.1|localhost|host\.docker\.internal")


def parse(path):
    values = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("export "):
                line = line[len("export "):]
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
            if not m:
                continue
            key, value = m.groups()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key] = value
    return values


def aws(*args, payload=None):
    """Run the AWS CLI; a payload (it may hold a secret) goes through a 0600 file."""
    cmd = ["aws", *args]
    path = None
    if payload is not None:
        path = os.path.join(tmp, "payload.json")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)
        cmd += ["--cli-input-json", f"file://{path}"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        if path:
            os.unlink(path)
    if done.returncode != 0:
        last = (done.stderr.strip().splitlines() or ["(no message)"])[-1]
        sys.exit(f"aws {args[0]} {args[1]} failed: {last}")
    return done.stdout


def put(name, value):
    aws("ssm", "put-parameter", payload={"Name": name, "Value": value, "Type": "SecureString", "Overwrite": True})
    aws("ssm", "add-tags-to-resource", "--resource-type", "Parameter", "--resource-id", name,
        "--tags", f"Key=Project,Value={project}")


def names_under(path):
    out = aws("ssm", "describe-parameters", "--parameter-filters", f"Key=Path,Option=Recursive,Values={path}",
              "--query", "Parameters[].Name", "--output", "json")
    return set(json.loads(out) or [])


values = parse(env_file)
for key in OPTIONAL:
    if not values.get(key) and os.environ.get(key):
        values[key] = os.environ[key]

uploaded, skipped = set(), []
for key in sorted(values):
    value = values[key]
    if key in NOT_HERE:
        skipped.append(f"{key} (kept in /swe/edge/cloud_url)")
    elif not value:
        skipped.append(f"{key} (empty)")
    elif value.startswith("change-me"):
        skipped.append(f"{key} (placeholder: run scripts/setup.sh)")
    elif LOCAL.search(value):
        skipped.append(f"{key} (an address on this machine)")
    else:
        put(f"/swe/env/{key}", value)
        uploaded.add(key)
        print(f"  ✓ /swe/env/{key}", file=sys.stderr)
for item in skipped:
    print(f"  - skipped {item}", file=sys.stderr)
for key in OPTIONAL:
    if key not in uploaded:
        print(f"  - optional {key} not set", file=sys.stderr)
missing = [k for k in NEEDED if k not in uploaded]
if missing:
    print(f"! not uploaded but needed in the cloud: {', '.join(missing)}", file=sys.stderr)

if prune:
    for name in sorted(names_under("/swe/env") - {f"/swe/env/{k}" for k in uploaded}):
        aws("ssm", "delete-parameter", "--name", name)
        print(f"  ✗ deleted {name}", file=sys.stderr)

edge = "/swe/edge/origin_verify"
if rotate or edge not in names_under("/swe/edge"):
    put(edge, secrets.token_hex(32))
    print(f"  ✓ {edge} (new: run 60_edge.sh so CloudFront and the ALB use it)", file=sys.stderr)
else:
    print(f"  ✓ {edge} (kept)", file=sys.stderr)
PY
ok "done; next: infra/aws/30_data.sh"
