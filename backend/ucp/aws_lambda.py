"""The product on AWS Lambda (docs/lambda-plan.md, L1, L2, L6). The gateway and the admin API run unchanged under
uvicorn inside a function, started by the Lambda Web Adapter:

    uvicorn --factory ucp.aws_lambda:gateway        (and :admin)

What is particular to running there is kept here: the secrets read when an instance starts, the two headers
CloudFront's signing changes, and the database connections closed after each request. `ops` is a third function's
handler, for the one-off jobs the scripts in infra/aws run.
"""

import contextlib
import io
import json
import os
import runpy
import sys

from ucp import aws

# Secrets Manager names, under the deployment's prefix, and the settings they fill (ucp.settings).
SECRETS = {
    "session-keys": "UCP_SESSION_KEYS",
    "host-secrets": "UCP_HOST_SECRETS",
    "secrets-key": "UCP_SECRETS_KEY",
    "agent-profiles": "UCP_AGENT_PROFILES",
}
# CloudFront signs each request to the function, which replaces the Authorization header; a CloudFront Function
# copies the visitor's own to this header first (infra/aws/stack/edge.tf).
FORWARDED = b"x-ucp-authorization"
JOBS = ("ucp.migrate", "ucp.widgets", "ucp.admin", "ucp.pf")
PREPARED = "UCP_PREPARED"  # set once an instance has read its secrets, so a second job in it does not read again


def prepare() -> None:
    """Reads the deployment's secrets into the settings the app reads, once per instance: Lambda cannot inject
    them as a container platform does. With them come the settings known only once everything is built, such as
    the public addresses (infra/aws/stack/secrets.tf). A setting already in the environment is left as it is."""
    prefix = os.environ.get("UCP_SECRETS_FROM")
    if not prefix or PREPARED in os.environ:
        return
    for name, setting in SECRETS.items():
        if setting not in os.environ:
            os.environ[setting] = aws.secret(f"{prefix}/{name}", aws.region())
    for setting, value in json.loads(aws.secret(f"{prefix}/settings", aws.region())).items():
        os.environ.setdefault(setting, value)
    os.environ[PREPARED] = "1"


class Edge:
    """Between CloudFront and the app: gives the app the visitor's Authorization header back in place of
    CloudFront's signature, and closes the database's connections when the request is over. One instance serves one
    request at a time, and a connection left open would keep the database from pausing (L3)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = scope["headers"]
        if forwarded := dict(headers).get(FORWARDED):
            ours = (b"authorization", FORWARDED)
            headers = [*((name, value) for name, value in headers if name not in ours), (ours[0], forwarded)]
        try:
            await self.app({**scope, "headers": headers}, receive, send)
        finally:
            if store := getattr(self.app.state, "store", None):
                await store.engine.dispose()


def gateway():
    prepare()
    from ucp.gateway.app import create_app

    return Edge(create_app())


def admin():
    prepare()
    from ucp.admin.app import create_app

    return Edge(create_app())


def ops(event: dict, context=None) -> dict:
    """Runs one of the product's own commands, as `python -m MODULE ARGS` would: the migrations, a widget file, the
    first administrator, the PF check. Returns its exit code and what it printed."""
    module, args = event["module"], [str(arg) for arg in event.get("args", [])]
    if module not in JOBS:
        raise ValueError(f"not a job: {module}")
    prepare()
    printed, code, argv = io.StringIO(), 0, sys.argv
    sys.argv = [module, *args]
    try:
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            runpy.run_module(module, run_name="__main__")
    except SystemExit as stopped:  # how a command says it failed: a number, or a message for the operator
        if not isinstance(stopped.code, int | None):
            printed.write(str(stopped.code))
        code = stopped.code if isinstance(stopped.code, int) else int(stopped.code is not None)
    finally:
        sys.argv = argv
    return {"exit": code, "output": printed.getvalue()[-6000:]}
