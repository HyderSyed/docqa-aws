#!/usr/bin/env bash
# Finishes the deployment after deploy.sh has created the stack and stored the API keys:
# creates the OpenSearch index, uploads the embeddings, tests the search, and prints the app URL.
#
#   export OPENAI_API_KEY='...'      (needed to embed the test query)
#   bash deploy/finish.sh
set -euo pipefail
cd "$(dirname "$0")/.."

: "${OPENAI_API_KEY:?set OPENAI_API_KEY first}"
export AWS_REGION=us-east-1   # the stack lives here; ignore any stale value left in the shell

output() {
  aws cloudformation describe-stacks --stack-name docqa --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

export OPENSEARCH_ENDPOINT="$(output OpenSearchEndpoint)"
[ -n "$OPENSEARCH_ENDPOINT" ] || { echo "Could not read the OpenSearch endpoint from the stack."; exit 1; }
echo "OpenSearch endpoint: $OPENSEARCH_ENDPOINT"

echo "== create the index"
python opensearch_store.py create

echo "== upload the embeddings"
python opensearch_store.py load

echo "== test the search"
python opensearch_store.py query "${SMOKE_QUERY:-What is this collection about?}" | head -5

echo
echo "Done. Chat UI (private - only your current IP can open it):"
output AppUrl
