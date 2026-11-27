"""What is particular to running on AWS Lambda (ucp.aws_lambda; docs/lambda-plan.md, L2, L3, L6): the secrets read
when an instance starts, the visitor's Authorization header given back to the app after CloudFront's signing took its
place, the database's connections closed after every request, and the one-off jobs."""

import asyncio
import json
import os
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_public import document
from tests.test_sessions import KEYS
from tests.test_turns import Visitor, events, settings_for, wait_for
from ucp import aws, aws_lambda
from ucp.gateway.app import create_app
from ucp.settings import Settings
from ucp.store import Store
from ucp.widgets import seed

BASE = "https://chat.example.net"
SIGNED_BY_CLOUDFRONT = "AWS4-HMAC-SHA256 Credential=ASIAEXAMPLE/20261127/us-east-1/lambda/aws4_request, Signature=0"


@pytest.fixture
def widget(database_url):
    widget_id = f"w_{secrets.token_hex(4)}"

    async def publish():
        engine = create_async_engine(database_url)
        await seed(Store(engine), {widget_id: document()})
        await engine.dispose()

    asyncio.run(publish())
    return widget_id


@pytest.fixture
def behind_cloudfront(database_url):
    app = create_app(Settings(database_url=database_url, session_keys=KEYS))
    with TestClient(aws_lambda.Edge(app), base_url=BASE) as client:
        client.inner = app
        yield client


def test_the_visitors_authorization_header_reaches_the_app_and_cloudfronts_signature_never_does(
    behind_cloudfront, widget
):
    client = behind_cloudfront
    token = client.post("/v1/sessions", json={"widget_id": widget, "host_token": None}).json()["token"]
    # As a request arrives at the function: CloudFront's signature in Authorization, the visitor's own copied aside.
    as_forwarded = {"authorization": SIGNED_BY_CLOUDFRONT, "x-ucp-authorization": f"Bearer {token}"}

    assert client.post("/v1/conversations", headers=as_forwarded).status_code == 201
    # With no header of the visitor's, CloudFront's is not mistaken for one.
    refused = client.post("/v1/conversations", headers={"authorization": SIGNED_BY_CLOUDFRONT})
    assert refused.json()["code"] == "session_expired"
    # Reached without CloudFront (a developer's machine), the header is simply the visitor's.
    assert client.post("/v1/conversations", headers={"authorization": f"Bearer {token}"}).status_code == 201


def test_no_database_connection_outlives_a_request_so_the_database_can_pause(behind_cloudfront, widget):
    client = behind_cloudfront
    pool = lambda: client.inner.state.store.engine.pool  # noqa: E731 - disposing gives the engine a new pool

    assert client.post("/v1/sessions", json={"widget_id": widget, "host_token": None}).status_code == 200
    assert pool().checkedout() == 0 and pool().checkedin() == 0  # none in use, and none kept open either
    assert client.get("/readyz").status_code == 200  # and the next request connects again
    assert pool().checkedin() == 0


def test_an_answer_streams_whole_through_the_entry_and_only_then_are_the_connections_closed(database_url, fake_pf):
    widget_id = f"w_{secrets.token_hex(4)}"

    async def publish():
        engine = create_async_engine(database_url)
        await seed(Store(engine), {widget_id: document(agent_profile="fake")})
        await engine.dispose()

    asyncio.run(publish())
    app = create_app(settings_for(database_url, fake_pf))
    with TestClient(aws_lambda.Edge(app), base_url=BASE) as client:
        visitor = Visitor(client, widget_id)
        conversation = visitor.conversation()

        streamed = events(visitor.ask(conversation, "Hello"))

        # The answer is written by a task beside the request: the entry must not close its connections under it.
        assert [streamed[0].type, streamed[-1].type] == ["message.started", "message.completed"]
        assert wait_for(visitor, conversation, streamed[0].message_id).status == "complete"
        pool = app.state.store.engine.pool
        assert (pool.checkedout(), pool.checkedin()) == (0, 0)


def test_the_deployments_secrets_become_the_settings_the_app_reads_once_per_instance(monkeypatch):
    asked = []

    def stored(name: str, region: str) -> str:
        asked.append((name, region))
        late = {"UCP_PUBLIC_ORIGIN": "https://chat.example.net", "UCP_HOST_SECRETS": "never: it is already set"}
        return json.dumps(late) if name.endswith("/settings") else f"value of {name}"

    monkeypatch.setattr(aws, "secret", stored)
    monkeypatch.setattr(os, "environ", dict(os.environ))  # what the instance sets must not outlive this test
    monkeypatch.setenv("UCP_REGION", "eu-west-2")
    for setting in aws_lambda.SECRETS.values():
        os.environ.pop(setting, None)

    aws_lambda.prepare()  # not on Lambda: nothing is read
    assert asked == []

    monkeypatch.setenv("UCP_SECRETS_FROM", "ucp-prod")
    monkeypatch.setenv("UCP_HOST_SECRETS", "{}")  # one already set, say by a test of the function itself
    aws_lambda.prepare()
    aws_lambda.prepare()  # a second job in the same instance reads nothing again
    assert sorted(asked) == [
        ("ucp-prod/agent-profiles", "eu-west-2"),
        ("ucp-prod/secrets-key", "eu-west-2"),
        ("ucp-prod/session-keys", "eu-west-2"),
        ("ucp-prod/settings", "eu-west-2"),
    ]
    settings = Settings.from_env()
    assert settings.session_keys == "value of ucp-prod/session-keys"
    assert settings.public_origin == "https://chat.example.net"  # known only once the addresses exist
    assert settings.host_secrets == "{}"  # what was already set stays


def test_a_one_off_job_runs_a_command_of_ours_and_reports_what_it_printed_and_how_it_ended(database_url, monkeypatch):
    monkeypatch.setenv("UCP_DATABASE_URL", database_url)

    migrated = aws_lambda.ops({"module": "ucp.migrate"})
    assert migrated["exit"] == 0

    made = aws_lambda.ops({"module": "ucp.widgets", "args": ["new-id"]})
    assert made["exit"] == 0 and made["output"].startswith("w_")

    monkeypatch.delenv("UCP_ADMIN_ISSUER", raising=False)
    refused = aws_lambda.ops({"module": "ucp.admin", "args": ["first-administrator", "someone"]})
    assert refused["exit"] == 1 and "UCP_ADMIN_ISSUER" in refused["output"]

    with pytest.raises(ValueError, match="not a job"):
        aws_lambda.ops({"module": "os"})
