#!/usr/bin/env bash
# The real A2A traffic behind the phone chat, live, drawn as a sequence diagram in plain text: the
# agents in boxes, each message an arrow from sender to receiver (── request, ┄┄ answer) with its
# time, kind, messageId or taskId and the text that was sent (a DataPart as its type and fields).
# LG Home Agent asking a cloud agent itself (with the Agent Hub's pass for that chat turn), the
# agent's answer, the agents' context.query and device.control to each other and to LG Home Agent.
# Read from CloudWatch on AWS: the Hub's log (/swe/core) and the cloud agents' (/swe/partners), in
# one live stream.
#
#   scripts/a2a_log.sh               in this terminal, from now on (Ctrl-C to stop)
#   scripts/a2a_log.sh --html        in a browser page like a terminal (127.0.0.1:8787): the messages
#                                    as text, live (or the drawing); a click opens the JSON (--port N)
#   scripts/a2a_log.sh --since 30m   the last 30 minutes first (s, m or h), then live
#   scripts/a2a_log.sh --json        in the terminal, each message's whole JSON body too (--full:
#                                    long lists and texts unfolded)
#
# Needs the AWS CLI and the profile sw26a2a (AWS_PROFILE picks another; region ap-northeast-2). No
# SSH: the services run on Fargate and write their logs to CloudWatch (a live tail costs about
# $0.01 a minute; a session ends after 3 hours and this starts the next one). The services mask
# before they log a line (services/agenthub/wire.py, partners/partners/wire.py): photos and records
# always, people's words and answers unless the account is in the Hub's A2A_WIRE_TEXT (.env); no
# header, token or pass is ever logged.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
since="" html="" port=8787 flags=()
while [ $# -gt 0 ]; do
  case "$1" in
    --since) since=${2:?--since needs a duration such as 30m or 2h}; shift 2 ;;
    --html) html=1; shift ;;
    --port) port=${2:?--port needs a number}; shift 2 ;;
    --json | --full) flags+=("$1"); shift ;;
    -h | --help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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
pattern='"A2A-WIRE"'
trap 'exit 130' INT TERM
lines() {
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
  while :; do  # a live tail session lasts at most 3 hours
    aws logs start-live-tail --mode print-only --log-event-filter-pattern "$pattern" \
      --log-group-identifiers "arn:aws:logs:${AWS_REGION}:${account}:log-group:/swe/core" \
      "arn:aws:logs:${AWS_REGION}:${account}:log-group:/swe/partners" || sleep 3
  done
}
if [ -n "$html" ]; then
  lines | python3 -u "$here/a2a_view.py" --port "$port"
else
  lines | python3 -u "$here/a2a_log.py" ${flags[@]+"${flags[@]}"}
fi
