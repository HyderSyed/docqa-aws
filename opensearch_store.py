"""OpenSearch vector store for your document chunks (semantic / k-NN search only).

Setup (env vars):
    OPENSEARCH_ENDPOINT   e.g. search-docqa-vectors-xxxx.us-east-1.es.amazonaws.com   (no https://)
    AWS_REGION            default us-east-1
    OPENAI_API_KEY        for embedding queries (the chunk vectors come from embeddings/*.npz)

Usage:
    python opensearch_store.py create     # create the index (fails if it exists)
    python opensearch_store.py load       # bulk-load chunks + vectors from embeddings/text-embedding-3-large.npz
    python opensearch_store.py query "your question here"

One document per markdown chunk, embedded whole (no further splitting).
Vectors are L2-normalised, so inner product == cosine similarity.
"""
import os
import re
import sys
from pathlib import Path

import boto3
import numpy as np
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection, helpers

INDEX = os.environ.get("OPENSEARCH_INDEX", "docqa-chunks")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "text-embedding-3-large")
REGION = os.environ.get("AWS_REGION", "us-east-1")
DIM = 3072


def client() -> OpenSearch:
    auth = AWSV4SignerAuth(boto3.Session().get_credentials(), REGION, "es")
    return OpenSearch(
        hosts=[{"host": os.environ["OPENSEARCH_ENDPOINT"], "port": 443}],
        http_auth=auth, use_ssl=True, verify_certs=True,
        connection_class=RequestsHttpConnection, timeout=30,
    )


def create_index(os_client: OpenSearch) -> None:
    if os_client.indices.exists(index=INDEX):
        print(f"index {INDEX} already exists - leaving it as is")
        return
    os_client.indices.create(index=INDEX, body={
        "settings": {"index": {"knn": True}},
        "mappings": {"properties": {
            "embedding": {
                "type": "knn_vector", "dimension": DIM,
                "method": {"name": "hnsw", "engine": "faiss", "space_type": "innerproduct",
                           "parameters": {"ef_construction": 128, "m": 16}},
            },
            "text": {"type": "text"},          # full chunk incl. its trailing [Source: ...] tag
            "citation": {"type": "keyword"},   # the [Source: ...] tag, copied exactly
            "report": {"type": "keyword"},
            "file": {"type": "keyword"},
        }},
    })


def load(os_client: OpenSearch) -> None:
    data = np.load(Path("embeddings") / f"{EMBED_MODEL}.npz", allow_pickle=True)
    vectors, files, texts = data["vectors"], [str(f) for f in data["files"]], [str(t) for t in data["texts"]]

    def actions():
        for v, f, t in zip(vectors, files, texts):
            tags = re.findall(r"\[Source: [^\]]+\]", t)
            cite = tags[-1] if tags else ""   # chunks may or may not end with a [Source: ...] tag
            yield {"_index": INDEX, "_id": f, "_source": {
                "embedding": v.tolist(), "text": t, "citation": cite,
                "report": f.split("/")[1], "file": f}}

    ok, errors = helpers.bulk(os_client, actions(), chunk_size=100, raise_on_error=False)
    print(f"indexed {ok} documents, {len(errors)} errors")
    os_client.indices.refresh(index=INDEX)


def search(query: str, n: int = 12) -> list[dict]:
    """Embed the query with the SAME model as the chunks, then k-NN search."""
    from openai import OpenAI
    q = np.array(OpenAI().embeddings.create(model=EMBED_MODEL, input=[query]).data[0].embedding, dtype=np.float32)
    q /= np.linalg.norm(q)
    res = client().search(index=INDEX, body={
        "size": n, "_source": ["text", "file"],
        "query": {"knn": {"embedding": {"vector": q.tolist(), "k": n}}},
    })
    return [{"content": {"text": h["_source"]["text"], "type": "TEXT"},
             "location": {"type": "S3", "s3Location": {"uri": f"s3://docqa/{h['_source']['file']}"}},
             "score": h["_score"]} for h in res["hits"]["hits"]]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "create":
        create_index(client())
    elif cmd == "load":
        load(client())
    elif cmd == "query":
        for r in search(" ".join(sys.argv[2:])):
            print(f"{r['score']:.3f}", re.findall(r"\[Source: [^\]]+\]", r["content"]["text"])[-1])
    else:
        print(__doc__)
