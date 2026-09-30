#!/usr/bin/env bash
# Deploy the whole DOCQA stack, then upload the embeddings.
#
#   export ANTHROPIC_API_KEY=... OPENAI_API_KEY=...
#   bash deploy/deploy.sh
#
# Run from the project root. Uses your configured AWS CLI credentials (region: us-east-1 unless AWS_REGION is set).
set -euo pipefail

STACK=docqa
REGION="${AWS_REGION:-us-east-1}"
: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY}"
: "${OPENAI_API_KEY:?set OPENAI_API_KEY}"

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
ADMIN_ARN=$(aws sts get-caller-identity --query Arn --output text)
MY_IP=$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')
BUCKET="docqa-deploy-${ACCOUNT}-${REGION}"
BUILD=deploy/build
ZIP=deploy/docqa-lambda.zip

echo "== 1/6 build the Lambda package (linux x86_64, python 3.12, inside Docker)"
# pip on Windows evaluates markers for Windows (e.g. mcp -> pywin32) and cannot resolve the pinned versions for Linux,
# so the build runs in a Linux container. Needs Docker Desktop running.
docker info >/dev/null 2>&1 || { echo "Docker is not running - start Docker Desktop and re-run."; exit 1; }
rm -rf "$BUILD" "$ZIP"
HOST_DIR="$(pwd -W 2>/dev/null || pwd)"
MSYS_NO_PATHCONV=1 docker run --rm --platform linux/amd64     -v "$HOST_DIR:/src:ro" -v "$HOST_DIR/deploy:/out" python:3.12-slim     sh /src/deploy/build_in_container.sh     || { echo "Docker build FAILED (exit code $?) - nothing was deployed."; exit 1; }
[ -f "$ZIP" ] || { echo "Docker build finished but $ZIP was not created - nothing was deployed."; exit 1; }

echo "== 2/6 upload the package to s3://$BUCKET"
aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null || aws s3 mb "s3://$BUCKET" --region "$REGION"
KEY="docqa-lambda-$(date +%Y%m%d%H%M%S).zip"
aws s3 cp "$ZIP" "s3://$BUCKET/$KEY" --only-show-errors

echo "== 3/6 deploy the CloudFormation stack (the OpenSearch domain takes ~15-25 min the first time)"
aws cloudformation deploy --stack-name "$STACK" --region "$REGION" \
    --template-file deploy/template.yaml --capabilities CAPABILITY_IAM \
    --parameter-overrides AdminPrincipalArn="$ADMIN_ARN" CodeBucket="$BUCKET" CodeKey="$KEY" AllowedCidr="${MY_IP}/32" \
    --no-fail-on-empty-changeset

out() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
        --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
ENDPOINT=$(out OpenSearchEndpoint); APP_URL=$(out AppUrl); SECRET=$(out SecretName)

echo "== 4/6 store the API keys in Secrets Manager"
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT          # always delete the key file, even if a later command fails
python - "$TMP" <<'PY'
import json, os, sys
open(sys.argv[1], "w").write(json.dumps({"ANTHROPIC_API_KEY": os.environ["ANTHROPIC_API_KEY"],
                                          "OPENAI_API_KEY": os.environ["OPENAI_API_KEY"]}))
PY
# The AWS CLI on Windows is a native program and cannot read Git Bash's /tmp paths; convert to a Windows path.
TMP_FOR_AWS=$(cygpath -m "$TMP" 2>/dev/null || echo "$TMP")
aws secretsmanager put-secret-value --secret-id "$SECRET" --region "$REGION"     --secret-string "file://$TMP_FOR_AWS" --output text --query Name
rm -f "$TMP"

echo "== 5/6 create the index and upload the embeddings"
export OPENSEARCH_ENDPOINT="$ENDPOINT" AWS_REGION="$REGION"
python opensearch_store.py create
python opensearch_store.py load

echo "== 6/6 smoke test"
python opensearch_store.py query "${SMOKE_QUERY:-What is this collection about?}" | head -3

echo
echo "Done. The API is PRIVATE: only your current IP (${MY_IP}) can open it."
echo "Chat UI:  $APP_URL"
echo "Open it to others for a demo:  bash deploy/toggle.sh public     (lock again: bash deploy/toggle.sh private)"
