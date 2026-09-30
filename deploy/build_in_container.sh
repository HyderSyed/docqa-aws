#!/bin/sh
# Runs INSIDE the python:3.12-slim container (see deploy.sh). All the small files are written to the container's own
# filesystem; only the finished zip is written to the mounted folder (/out).
set -e
pip install -r /src/deploy/requirements.txt --target /tmp/build --only-binary=:all: --quiet --no-cache-dir
# boto3/botocore are already in the Lambda runtime
rm -rf /tmp/build/boto3* /tmp/build/botocore* /tmp/build/s3transfer*
cp /src/deploy/handler.py /src/deploy/index.html /src/system_prompt.py /tmp/build/
python - <<'PY'
import os, zipfile
src, out = "/tmp/build", "/out/docqa-lambda.zip"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, _, files in os.walk(src):
        for f in files:
            p = os.path.join(root, f)
            z.write(p, os.path.relpath(p, src))
print(f"zip size: {os.path.getsize(out)/1e6:.1f} MB")
PY
