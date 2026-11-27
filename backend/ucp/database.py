"""The one way a database engine is made. On AWS the database is Aurora PostgreSQL Serverless behind its internet
access gateway, which takes no password: each connection signs in with a 15-minute token made from the function's own
role (docs/lambda-plan.md, L3). UCP_DATABASE_IAM=1 turns that on; the address then names the user and no password.
"""

import os
import ssl
from datetime import UTC, datetime

from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ucp import aws

RESUMING = 75  # seconds a connection may take: a paused database resumes in about 15, in 30 or more after a day


def engine(url: str, **options) -> AsyncEngine:
    if os.environ.get("UCP_DATABASE_IAM"):
        address = make_url(url)

        async def token() -> str:
            creds = await aws.credentials()
            return aws.database_token(address.host, address.port or 5432, address.username, aws.region(), creds, _now())

        # The gateway's certificate is one of AWS's own, checked against the machine's trusted authorities: the
        # driver's "verify-full" would look for a certificate file of its own instead, and find none.
        secured = {"password": token, "timeout": RESUMING, "ssl": ssl.create_default_context()}
        options["connect_args"] = {**options.get("connect_args", {}), **secured}
    return create_async_engine(url, **options)


def _now() -> datetime:
    return datetime.now(UTC)
