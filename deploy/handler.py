"""Document Q&A Lambda: an agent (Claude via the Anthropic API) that answers from your own documents.

    GET  /  -> the chat page (index.html)
    POST /  -> {"user_query": "...", "session_id": "..."}  ->  {"answer": "..."}

Retrieval is semantic: the question is embedded with OpenAI and matched against chunk vectors in OpenSearch.
Conversation history is kept per session in DynamoDB. Logs go to CloudWatch through the standard logger.
"""
import base64
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError
from openai import OpenAI
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection
from strands import Agent, tool
from strands.models.anthropic import AnthropicModel

from system_prompt import SYSTEM_PROMPT

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TABLE_NAME = os.environ["DYNAMODB_TABLE"]
OS_ENDPOINT = os.environ["OPENSEARCH_ENDPOINT"]
OS_INDEX = os.environ.get("OPENSEARCH_INDEX", "docqa-chunks")
CLAUDE_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "text-embedding-3-large")
RESULTS = 12            # chunks returned per question
HISTORY_TURNS = 5       # previous turns passed to the model
HISTORY_DAYS = 180      # how long a session is kept
PAGE = os.path.join(os.path.dirname(__file__), "index.html")

# API keys come from Secrets Manager, read once per cold start.
_keys = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["SECRET_ID"])["SecretString"])
_openai = OpenAI(api_key=_keys["OPENAI_API_KEY"])
_sessions = boto3.resource("dynamodb").Table(TABLE_NAME)
_search_client = OpenSearch(
    hosts=[{"host": OS_ENDPOINT, "port": 443}],
    http_auth=AWSV4SignerAuth(boto3.Session().get_credentials(), os.environ["AWS_REGION"], "es"),
    use_ssl=True, verify_certs=True, connection_class=RequestsHttpConnection, timeout=20,
)


def _embed(text: str) -> list[float]:
    vector = _openai.embeddings.create(model=EMBED_MODEL, input=[text]).data[0].embedding
    length = sum(x * x for x in vector) ** 0.5
    return [x / length for x in vector]  # chunk vectors are stored normalised


@tool
def search_documents(query: str, number_of_results: int = RESULTS):
    """
    Search the document collection and return the passages most relevant to the query.
    :param query: What to look for, phrased as a search query.
    :param number_of_results: How many passages to return. Always use the default. Call this tool once per question.
    :return: Matching passages; each one ends with its source tag.
    """
    try:
        response = _search_client.search(index=OS_INDEX, body={
            "size": number_of_results,
            "_source": ["text", "file"],
            "query": {"knn": {"embedding": {"vector": _embed(query), "k": number_of_results}}},
        })
        hits = response["hits"]["hits"]
        logger.info("search returned %d passages", len(hits))
        return [{"text": h["_source"]["text"], "file": h["_source"]["file"], "score": h["_score"]} for h in hits]
    except Exception:
        logger.exception("search failed")
        return None


def _load_history(session_id: str) -> list[dict]:
    try:
        item = _sessions.get_item(Key={"session_id": session_id}).get("Item")
        return list(item.get("messages", [])) if item else []
    except ClientError:
        logger.exception("could not read chat history - continuing without it")
        return []


def _save_history(session_id: str, messages: list[dict]) -> None:
    now = datetime.now(timezone.utc)
    try:
        _sessions.put_item(Item={
            "session_id": session_id,
            "messages": messages,
            "updated_at": now.isoformat(),
            "TTL": int((now + timedelta(days=HISTORY_DAYS)).timestamp()),
        })
    except ClientError:
        logger.exception("could not write chat history")


def _answer(question: str, history: list[dict]) -> tuple[str, int, int]:
    transcript = "".join(
        f"User: {m.get('query', '')}\nAssistant: {m.get('response', '')}\n" for m in history[-HISTORY_TURNS:]
    )
    agent = Agent(
        model=AnthropicModel(client_args={"api_key": _keys["ANTHROPIC_API_KEY"]}, model_id=CLAUDE_MODEL, max_tokens=2048),
        system_prompt=SYSTEM_PROMPT,
        tools=[search_documents],
        callback_handler=None,
    )
    result = agent(f"\nConversation so far:\n{transcript}\nCurrent question:\n{question}\n")
    message = result.message
    text = "".join(block["text"] for block in message["content"] if "text" in block)
    usage = (message.get("metadata") or {}).get("usage") or {}
    return text, int(usage.get("inputTokens") or 0), int(usage.get("outputTokens") or 0)


def _reply(status: int, payload: dict) -> dict[str, Any]:
    return {"statusCode": status, "headers": {"Content-Type": "application/json"}, "body": json.dumps(payload)}


def handler(event, _context) -> dict[str, Any]:
    method = (event.get("requestContext", {}).get("http", {}).get("method") or event.get("httpMethod") or "POST").upper()

    if method == "GET":
        with open(PAGE, encoding="utf-8") as f:
            return {"statusCode": 200, "headers": {"Content-Type": "text/html; charset=utf-8"}, "body": f.read()}

    try:
        raw = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        body = json.loads(raw)
        question, session_id = body.get("user_query"), body.get("session_id")
        if not question or not session_id:
            return _reply(400, {"error": "user_query and session_id are required"})

        history = _load_history(session_id)
        started = time.time()
        answer, tokens_in, tokens_out = _answer(question, history)
        logger.info("answered in %.1fs (history=%d turns)", time.time() - started, len(history))

        history.append({
            "query": question, "response": answer,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "input_tokens": tokens_in, "output_tokens": tokens_out,
        })
        _save_history(session_id, history)
        return _reply(200, {"answer": answer})
    except Exception:
        logger.exception("request failed")
        return _reply(500, {"error": "Something went wrong. Please try again."})
