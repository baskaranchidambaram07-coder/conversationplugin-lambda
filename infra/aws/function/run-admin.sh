#!/bin/sh
# Started by the AWS Lambda Web Adapter inside the admin function (infra/aws/stack/functions.tf): the admin API and
# the console, on the port the adapter passes requests to.
exec python3 -m uvicorn --factory ucp.aws_lambda:admin --host 127.0.0.1 --port "${AWS_LWA_PORT:-8000}" \
  --no-server-header --no-access-log --timeout-graceful-shutdown 5
