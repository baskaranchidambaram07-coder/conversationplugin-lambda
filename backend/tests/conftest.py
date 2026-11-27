import asyncio
import os
import re
import threading
import time

import pytest
import uvicorn
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import create_async_engine

import fakes3
from fakepf.app import create_app as fake_pf_app
from ucp import aws, migrate
from ucp.store import Store, counters

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
PF_SETTINGS = ("PF_BASE_URL", "PF_TENANT", "PF_API_KEY", "PF_USERNAME", "PF_PASSWORD", "PF_WORKSPACE_ID", "PF_AGENT_ID")
PF_SHAPED = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*|\b[0-9a-f]{24}\b|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")


def redact(text: str) -> str:
    """PF's address, credentials, IDs and tokens blanked, so a report from a run against PF can be shared (R13)."""
    for name in PF_SETTINGS:
        if value := os.environ.get(name):
            text = text.replace(value, f"<{name}>")
    return PF_SHAPED.sub("<id>", text)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    if report.failed and os.environ.get("UCP_PF_STAGING") == "1":
        report.longrepr = redact(str(report.longrepr))
        report.sections = [(title, redact(text)) for title, text in report.sections]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def database_url():
    """A test database emptied and migrated from nothing, once per run. Tests needing it skip without it."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    migrate.downgrade(TEST_DATABASE_URL)
    migrate.upgrade(TEST_DATABASE_URL)
    return TEST_DATABASE_URL


@pytest.fixture
async def store(database_url):
    engine = create_async_engine(database_url)
    yield Store(engine)
    await engine.dispose()


@pytest.fixture(scope="session")
def fake_pf():
    """The fake PF on a real port at 1/100 of recorded speed, so streams really stream and can really break."""
    config = uvicorn.Config(fake_pf_app(time_scale=0.01), host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(5)


@pytest.fixture(scope="session")
def _bucket():
    return fakes3.start()


@pytest.fixture
def fake_bucket(_bucket):
    """The stand-in for the bucket attached files are kept and scanned in (fakes3.py). Its scan answers at once
    unless a test says otherwise."""
    _bucket.delay, _bucket.verdicts = 0.0, {}
    return _bucket


@pytest.fixture(autouse=True)
def aws_keys(monkeypatch):
    """Made-up AWS credentials, so that nothing signs with a developer's own or asks the AWS command line."""
    monkeypatch.setattr(aws, "_held", aws.Credentials("AKIDTESTONLY", "not-a-real-secret", "a-session-token"))


@pytest.fixture(autouse=True)
def fresh_counts(request):
    """The counts every instance shares start from nothing in each test, as each gateway's own once did."""
    if "database_url" not in request.fixturenames:
        return

    async def clear(url: str) -> None:
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(delete(counters))
        await engine.dispose()

    asyncio.run(clear(request.getfixturevalue("database_url")))
