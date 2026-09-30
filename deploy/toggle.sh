#!/usr/bin/env bash
# Switch the DOCQA API between PRIVATE (only your IP) and PUBLIC (anyone with the link).
#
#   bash deploy/toggle.sh status
#   bash deploy/toggle.sh public            # open it up, e.g. for a demo
#   bash deploy/toggle.sh private           # lock it to your current public IP again
#   bash deploy/toggle.sh private 203.0.113.0/24   # lock it to a specific range instead
#
# This edits only the API's resource policy and redeploys the stage (takes a few seconds). Requests are throttled to
# 5/s either way. Re-running deploy.sh always resets the API to PRIVATE.
set -euo pipefail

STACK=docqa
REGION="${AWS_REGION:-us-east-1}"
MODE="${1:-status}"

API_ID=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
         --query "Stacks[0].Outputs[?OutputKey=='ApiId'].OutputValue" --output text)
URL="https://${API_ID}.execute-api.${REGION}.amazonaws.com/prod/"

current() {
  aws apigateway get-rest-api --rest-api-id "$API_ID" --region "$REGION" --output json | python -c "
import sys, json
raw = json.load(sys.stdin).get('policy') or ''
raw = raw.replace('\\\\\"', '\"')   # API Gateway returns the policy with escaped quotes
if not raw: print('NO POLICY (open)'); raise SystemExit
c = json.loads(raw)['Statement'][0].get('Condition')
print('PRIVATE - only ' + ', '.join(c['IpAddress']['aws:SourceIp']) if c else 'PUBLIC - anyone with the link')"
}

apply() {  # $1 = policy json
  local tmp; tmp=$(mktemp)
  python - "$tmp" "$1" <<'PY'
import json, sys
json.dump([{"op": "replace", "path": "/policy", "value": sys.argv[2]}], open(sys.argv[1], "w"))
PY
  aws apigateway update-rest-api --rest-api-id "$API_ID" --region "$REGION" \
      --patch-operations "file://$tmp" --query id --output text >/dev/null
  rm -f "$tmp"
  aws apigateway create-deployment --rest-api-id "$API_ID" --stage-name prod --region "$REGION" \
      --description "toggle $MODE $(date -u +%FT%TZ)" --query id --output text >/dev/null
}

case "$MODE" in
  status)
    echo "API: $(current)"; echo "URL: $URL" ;;
  public)
    apply '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":"*","Action":"execute-api:Invoke","Resource":"execute-api:/*"}]}'
    echo "API is now PUBLIC - anyone with this link can use it (and spend your API credits):"; echo "  $URL"
    echo "Lock it again with:  bash deploy/toggle.sh private" ;;
  private)
    CIDR="${2:-$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32}"
    apply "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":\"*\",\"Action\":\"execute-api:Invoke\",\"Resource\":\"execute-api:/*\",\"Condition\":{\"IpAddress\":{\"aws:SourceIp\":[\"$CIDR\"]}}}]}"
    echo "API is now PRIVATE - only $CIDR can reach it:"; echo "  $URL" ;;
  *) echo "usage: toggle.sh status|public|private [cidr]"; exit 1 ;;
esac
