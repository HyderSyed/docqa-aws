# docqa-aws

Deploy a small **question-answering assistant for your own documents** to AWS with one script.
Users ask questions on a simple web page; answers come only from your documents and end with a list of cited sources.

> **Status:** the pieces of this design have been run in one AWS account, but this generic version, with its renamed
> resources and rewritten handler, has **not** been deployed end to end yet. Treat it as a starting point and expect to fix
> a snag or two (see [Troubleshooting](#troubleshooting)).

## How it works

```
 Browser ──► API Gateway (REST) ──► Lambda ──► Anthropic API (Claude, through the Strands agent framework)
             private by default        │  │
             (IP allow-list)           │  └──► OpenAI API (embeds each question)
                                       ├─────► OpenSearch (k-NN vector search over your chunks)
                                       ├─────► DynamoDB   (per-session chat history, 180-day TTL)
                                       └─────► Secrets Manager (API keys)          Logs: CloudWatch
```

1. You split your documents into small text chunks: **one markdown file per chunk**. A chunk can end with a line like
   `[Source: <document>, <page or section>]`; the assistant copies those tags into its answers.
2. Each chunk is embedded with OpenAI `text-embedding-3-large` and stored in OpenSearch.
3. For each question, the agent calls one search tool, which embeds the question and fetches the 12 closest chunks.
4. Claude answers from those chunks only, following the rules in `system_prompt.py`.

No Amazon Bedrock is used.

## What you need

- An **AWS account** and an IAM user (or role) allowed to use CloudFormation, IAM (role creation), Lambda, API Gateway,
  DynamoDB, OpenSearch Service, Secrets Manager, S3 and CloudWatch Logs. Managed policies that cover this:
  `AWSCloudFormationFullAccess`, `IAMFullAccess`, `AWSLambda_FullAccess`, `AmazonAPIGatewayAdministrator`,
  `AmazonDynamoDBFullAccess`, `AmazonOpenSearchServiceFullAccess`, `SecretsManagerReadWrite`, `AmazonS3FullAccess`,
  `CloudWatchFullAccess`. Organisation-level restrictions can still block a deploy.
- The **AWS CLI**, configured for that user (`aws sts get-caller-identity` must work). The stack deploys to **us-east-1**.
- **Docker** (Docker Desktop is fine), running. The Lambda package is built in a Linux container.
- **Python 3.12** and `pip install -r requirements.txt`.
- A **bash shell** (Git Bash on Windows). Written and run on Windows with Git Bash; not yet tried on macOS or Linux.
- An **Anthropic API key** and an **OpenAI API key** of your own. Never commit them.

### Cost

The OpenSearch domain (one `m7g.large.search` node) bills **by the hour until you delete the stack**; check current AWS
pricing first. Lambda, DynamoDB, API Gateway and Secrets Manager cost very little at small scale. Every question spends a
small amount of Anthropic and OpenAI credit.

## 1. Add your documents

Put your chunks under `chunks/`, one `.md` file per chunk, any folder layout you like:

```
chunks/
  handbook/0001.md
  handbook/0002.md
  faq/0001.md
```

Then create the embeddings file that the deploy uploads (skip this if you already copied `embeddings/` over from
**docqa-ingest**, see below):

```bash
pip install -r requirements.txt
export OPENAI_API_KEY='...'
python embed_chunks.py        # writes embeddings/text-embedding-3-large.npz
```

**Starting from PDFs?** Use the companion repository **docqa-ingest**. It converts PDF pages into chunks (each ending with a
source line) and creates the embeddings file. Clone the two repositories **side by side** in the same parent folder, follow the
`docqa-ingest` README, and its last step copies `chunks/` and `embeddings/` into this folder. Then continue with step 2 below.

```bash
git clone https://github.com/<owner>/docqa-ingest.git     # replace <owner> with the GitHub account that owns it
```

**Starting from something else** (web pages, text files)? Write your own chunks. Smaller chunks that each cover one idea, and
end with a source tag, work best. This repository does not include any documents.

Optionally edit `system_prompt.py` to describe your documents and your answering rules.

## 2. Deploy

```bash
export ANTHROPIC_API_KEY='...'
export OPENAI_API_KEY='...'
bash deploy/deploy.sh 2>&1 | tee deploy_run.log
```

The script builds the Lambda package in Docker, uploads it to a new S3 bucket (`docqa-deploy-<account>-us-east-1`),
deploys the CloudFormation stack `docqa`, stores the two API keys in Secrets Manager, creates the OpenSearch index and
uploads your embeddings. The first run takes **15-25 minutes** because OpenSearch is slow to create.

If it stops after the stack exists (for example at the embeddings step), you do not have to start over:

```bash
bash deploy/finish.sh
```

It prints the URL of the chat page at the end.

## 3. Use it

Open the printed URL **from the machine you deployed from**. The API starts **private**: only your public IP at deploy
time is allowed; everyone else gets a 403.

```bash
bash deploy/toggle.sh status     # PRIVATE (which IP) or PUBLIC
bash deploy/toggle.sh public     # open to anyone with the link, e.g. for a demo
bash deploy/toggle.sh private    # lock it to your current IP again
```

While public, anyone with the link can ask questions and spend **your** API credits. The API is throttled to 5 requests
per second but has no login. Re-running `deploy.sh` always resets the API to private. If your IP changes, run
`bash deploy/toggle.sh private`.

## 4. Tear it down

```bash
aws cloudformation delete-stack --stack-name docqa
```

This removes the OpenSearch domain, Lambda, API, DynamoDB table and the secret. It does **not** remove:

- the S3 bucket `docqa-deploy-<account>-us-east-1` (delete it and its zip files yourself), or
- the secret name for 7 days (AWS keeps it in a recovery window). To redeploy immediately:
  `aws secretsmanager delete-secret --secret-id docqa/api-keys --force-delete-without-recovery`

## Repository layout

| Path | Purpose |
|---|---|
| `deploy/template.yaml` | CloudFormation: OpenSearch, Lambda, API Gateway, DynamoDB, Secrets Manager, logs |
| `deploy/deploy.sh` | One command: build, deploy, store keys, upload embeddings |
| `deploy/finish.sh` | Finishes a deploy that stopped after the stack was created |
| `deploy/toggle.sh` | Switch the API between private and public |
| `deploy/handler.py` | The Lambda: serves the chat page (`GET /`) and answers questions (`POST /`) |
| `deploy/index.html` | The chat page |
| `system_prompt.py` | The assistant's instructions |
| `embed_chunks.py` | Embeds every chunk with OpenAI |
| `opensearch_store.py` | Creates the vector index, loads embeddings, runs test queries |

## Security notes

- API keys live in Secrets Manager and are never written into the template or the Lambda's settings.
- The OpenSearch endpoint is public on the internet, but every request must be signed by the deploying user or the Lambda's role.
- There is **no PII filter**. Whatever a user types is sent to the model and stored as-is in DynamoDB for 180 days.
  Add one before letting people who might enter personal data use it.
- Rotate any API key that has been pasted into a chat, a ticket or a shared terminal.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Docker is not running` | Start Docker Desktop and re-run. |
| `InsufficientCapabilitiesException` | The stack creates an IAM role, so a deploy needs `--capabilities CAPABILITY_IAM`. `deploy.sh` passes it; use the script. |
| Package build fails on `pywin32` / `ResolutionImpossible` | pip on Windows cannot resolve Linux packages. Use the Docker build in `deploy.sh`. |
| Long commands break when pasted into Git Bash | Use the scripts instead of pasting multi-line commands. |
| `Could not connect to the endpoint URL ...us-east-1export...` | A stale `AWS_REGION` in your shell. Run `export AWS_REGION=us-east-1` on its own line, or open a new terminal. |
| `TypeError: IndicesClient.exists() takes 1 positional argument` | `opensearch-py` 3.x needs keyword arguments; already handled in `opensearch_store.py`. |
| The page shows 403 | Your IP is not the allowed one. Run `bash deploy/toggle.sh private` (or `public`). |
| The first question fails, the second works | A cold start plus a slow answer can exceed API Gateway's 29-second limit. Ask again. |
| Answers fail with an error | `aws logs tail /aws/lambda/docqa-agent --since 15m --no-cli-pager` shows the Lambda's error. |
| Redeploy fails because the secret exists | See "Tear it down" (the secret recovery window). |

## Known limitations

- Not yet deployed and tested end to end in this generic form; only tried in the author's Windows + Git Bash setup.
- Answer quality depends on your chunks and your system prompt; a model can still occasionally deviate from its instructions.
- API Gateway waits at most 29 seconds for the Lambda.

## License

No license has been chosen yet. Until one is added, all rights are reserved by the author.
