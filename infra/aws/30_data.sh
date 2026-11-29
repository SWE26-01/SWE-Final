#!/usr/bin/env bash
# PostgreSQL 16 on RDS for the Hub, Studio and the Collector (each makes its database at startup):
# swe-db, db.t4g.micro, 20 GB gp3, single-AZ, not public (swe-db security group: core only),
# master user `ambient` with POSTGRES_PASSWORD from SSM /swe/env/POSTGRES_PASSWORD. Safe to re-run:
# an existing instance is started if stopped; --reset-password sets the password from SSM again.
# Creating it takes about 10 minutes; the script waits.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_profile

reset=0
case "${1:-}" in
  "") ;;
  --reset-password) reset=1 ;;
  *) die "usage: infra/aws/30_data.sh [--reset-password]" ;;
esac
tmpdir

SUBNETS=$(subnet_ids) || die "run 10_network.sh first"
DB_SG=$(sg_id swe-db)
[ -n "$DB_SG" ] || die "no swe-db security group: run 10_network.sh first"
param_exists /swe/env/POSTGRES_PASSWORD || die "no /swe/env/POSTGRES_PASSWORD: run 20_secrets.sh first"

say "DB subnet group swe-db-subnets"
group=$(q rds describe-db-subnet-groups --query "DBSubnetGroups[?DBSubnetGroupName=='swe-db-subnets'] | [0].DBSubnetGroupName")
if [ -z "$group" ]; then
  aws rds create-db-subnet-group --db-subnet-group-name swe-db-subnets \
    --db-subnet-group-description "SWE PostgreSQL" --subnet-ids "${SUBNETS%,*}" "${SUBNETS#*,}" \
    --tags Key=Project,Value="$PROJECT" Key=Name,Value=swe-db-subnets >/dev/null
fi
ok "swe-db-subnets"

# Write a create/modify payload with the password to a private file: the password goes from SSM
# to Python on stdin (printf is a shell builtin), never on a command line or in the environment.
cat >"$SWE_TMP/payload.py" <<'PY'
import json, os, sys
path, extra = sys.argv[1], json.loads(sys.argv[2])
password = sys.stdin.read()
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({**extra, "MasterUserPassword": password}, f)
PY
password_payload() { # file extra-json
  local password
  password=$(param_value /swe/env/POSTGRES_PASSWORD) || die "cannot read /swe/env/POSTGRES_PASSWORD"
  [ "${#password}" -ge 8 ] || die "POSTGRES_PASSWORD is shorter than RDS allows (8)"
  printf '%s' "$password" | python3 "$SWE_TMP/payload.py" "$1" "$2"
}

say "RDS instance swe-db"
status=$(db_field DBInstanceStatus)
if [ -z "$status" ]; then
  version=$(q rds describe-db-engine-versions --engine postgres --db-parameter-group-family postgres16 \
    --default-only --query 'DBEngineVersions[0].EngineVersion')
  [ -n "$version" ] || die "RDS offers no PostgreSQL 16 in $REGION"
  password_payload "$SWE_TMP/db.json" "$(
    cat <<JSON
{"DBInstanceIdentifier": "swe-db", "Engine": "postgres", "EngineVersion": "$version",
 "DBInstanceClass": "db.t4g.micro", "AllocatedStorage": 20, "StorageType": "gp3",
 "StorageEncrypted": true, "MultiAZ": false, "PubliclyAccessible": false,
 "MasterUsername": "ambient", "DBSubnetGroupName": "swe-db-subnets",
 "VpcSecurityGroupIds": ["$DB_SG"], "BackupRetentionPeriod": 1, "CopyTagsToSnapshot": true,
 "DeletionProtection": false, "AutoMinorVersionUpgrade": true,
 "Tags": [{"Key": "Project", "Value": "$PROJECT"}, {"Key": "Name", "Value": "swe-db"}]}
JSON
  )"
  aws rds create-db-instance --cli-input-json "file://$SWE_TMP/db.json" >/dev/null
  rm -f "$SWE_TMP/db.json"
  ok "creating (about 10 minutes)"
elif [ "$status" = stopped ]; then
  aws rds start-db-instance --db-instance-identifier swe-db >/dev/null
  ok "was stopped: starting"
else
  ok "status $status"
fi
aws rds wait db-instance-available --db-instance-identifier swe-db

if [ "$reset" = 1 ]; then
  password_payload "$SWE_TMP/modify.json" '{"DBInstanceIdentifier": "swe-db", "ApplyImmediately": true}'
  aws rds modify-db-instance --cli-input-json "file://$SWE_TMP/modify.json" >/dev/null
  rm -f "$SWE_TMP/modify.json"
  ok "master password set from SSM"
  sleep 30
  aws rds wait db-instance-available --db-instance-identifier swe-db
fi

ok "swe-db available at $(db_field Endpoint.Address):5432 (private)"
echo "next: infra/aws/40_registry.sh" >&2
