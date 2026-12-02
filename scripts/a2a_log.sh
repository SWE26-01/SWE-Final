#!/usr/bin/env bash
# The A2A conversation behind the phone chat, live in this terminal: every step LG Home Agent and
# the agents take for a message (who asked whom, what kind of step, a one-line label), read from the
# Agent Hub's log on AWS (CloudWatch /swe/core, the hub container).
#
#   scripts/a2a_log.sh               from now on (Ctrl-C to stop)
#   scripts/a2a_log.sh --since 30m   the last 30 minutes first, then live
#
# Needs the AWS CLI and the profile sw26a2a (AWS_PROFILE picks another; region ap-northeast-2).
# No SSH: the services run on Fargate and write their logs to CloudWatch. The Hub logs only who
# talked to whom and each step's label (agenthub/turns.py `log_step`), never what people or agents
# said, a photo or a record's value. NO_COLOR=1 prints without colours.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
since=1m
case "${1:-}" in
  --since) since=${2:?--since needs a duration such as 30m or 2h} ;;
  -h | --help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) echo "unknown option $1 (see --help)" >&2; exit 2 ;;
esac
command -v aws >/dev/null || { echo "the AWS CLI is not installed (brew install awscli)" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is needed to format the lines" >&2; exit 1; }
export AWS_PROFILE=${AWS_PROFILE:-sw26a2a} AWS_REGION=${AWS_REGION:-ap-northeast-2}
aws sts get-caller-identity >/dev/null 2>&1 || {
  echo "AWS profile $AWS_PROFILE does not sign in (aws configure --profile $AWS_PROFILE)" >&2
  exit 1
}
aws logs tail /swe/core --log-stream-name-prefix core/hub --follow --since "$since" --format short \
  --filter-pattern '"A2A turn="' | python3 -u "$here/a2a_log.py"
