#!/bin/sh
# Started by the AWS Lambda Web Adapter inside the chat's function (infra/aws/stack/functions.tf): the app's own web
# server, on the port the adapter passes requests to. The adapter waits for /healthz before the first request.
exec python3 -m uvicorn --factory ucp.aws_lambda:gateway --host 127.0.0.1 --port "${AWS_LWA_PORT:-8000}" \
  --no-server-header --no-access-log --timeout-graceful-shutdown 5
