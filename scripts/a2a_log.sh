#!/usr/bin/env bash
# The real A2A traffic behind the phone chat, live in this terminal: each request and answer as the
# JSON that went over the wire. The cards LG Home Agent reads and its asks to the Agent Hub, the Hub's
# A2A SendMessage to an agent and the Task it gets back, the agents' own context.query and
# device.control to each other and to LG Home Agent. Read from CloudWatch on AWS: the Hub's log
# (/swe/core) and the cloud agents' (/swe/partners), in one live stream.
#
#   scripts/a2a_log.sh               from now on (Ctrl-C to stop)
#   scripts/a2a_log.sh --since 30m   the last 30 minutes first (s, m or h), then live
#   scripts/a2a_log.sh --full        long lists and texts unfolded
#
# Needs the AWS CLI and the profile sw26a2a (AWS_PROFILE picks another; region ap-northeast-2). No
# SSH: the services run on Fargate and write their logs to CloudWatch (a live tail costs about
# $0.01 a minute). People's words, answers, photos and records are masked before the services log a
# line (services/agenthub/wire.py, partners/partners/wire.py); no header (token) is ever logged.
# NO_COLOR=1 prints without colours.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
since="" full=""
while [ $# -gt 0 ]; do
  case "$1" in
    --since) since=${2:?--since needs a duration such as 30m or 2h}; shift 2 ;;
    --full) full=--full; shift ;;
    -h | --help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
done
command -v aws >/dev/null || { echo "the AWS CLI is not installed (brew install awscli)" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is needed to draw the messages" >&2; exit 1; }
export AWS_PROFILE=${AWS_PROFILE:-sw26a2a} AWS_REGION=${AWS_REGION:-ap-northeast-2}
account=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) || {
  echo "AWS profile $AWS_PROFILE does not sign in (aws configure --profile $AWS_PROFILE)" >&2
  exit 1
}
pattern='?"A2A-WIRE" ?"A2A turn="'
{
  if [ -n "$since" ]; then
    case "$since" in
      *h) seconds=$(( ${since%h} * 3600 )) ;; *m) seconds=$(( ${since%m} * 60 )) ;;
      *s) seconds=${since%s} ;; *) seconds=$since ;;
    esac
    start=$(( ($(date +%s) - seconds) * 1000 ))
    for group in /swe/core /swe/partners; do
      aws logs filter-log-events --log-group-name "$group" --start-time "$start" \
        --filter-pattern "$pattern" --query 'events[].[timestamp,message]' --output text
    done | sort -n | cut -f2-
  fi
  aws logs start-live-tail --mode print-only --log-event-filter-pattern "$pattern" \
    --log-group-identifiers "arn:aws:logs:${AWS_REGION}:${account}:log-group:/swe/core" \
    "arn:aws:logs:${AWS_REGION}:${account}:log-group:/swe/partners"
} | python3 -u "$here/a2a_log.py" $full
