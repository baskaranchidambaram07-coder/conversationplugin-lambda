"""What the product needs of AWS's APIs, with no AWS library (decided on 14 November for speech, kept for the Lambda
build): credentials, Signature Version 4 in headers or in the address, and the few calls built on them here: the
database's sign-in token and a secret read when a function starts. S3 is in ucp.blobs, speech in ucp.aws_speech.
"""

import asyncio
import hashlib
import hmac
import json
import os
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote, urlsplit

import httpx2

UNSIGNED = "UNSIGNED-PAYLOAD"  # S3 takes a signed address whose body is not part of the signature


def region() -> str:
    """The deployment's own region: where its database, its files and its speech are."""
    return os.environ.get("UCP_REGION") or os.environ.get("AWS_REGION") or "us-east-1"


class NoCredentials(Exception):
    """No AWS credentials where the process runs."""


@dataclass(frozen=True)
class Credentials:
    key: str
    secret: str
    token: str | None = None
    expires: float = float("inf")  # seconds since the epoch


_held: Credentials | None = None


def from_environment() -> Credentials | None:
    """The credentials Lambda gives a function, good for as long as the instance lives."""
    env = os.environ
    if env.get("AWS_ACCESS_KEY_ID") and env.get("AWS_SECRET_ACCESS_KEY"):
        return Credentials(env["AWS_ACCESS_KEY_ID"], env["AWS_SECRET_ACCESS_KEY"], env.get("AWS_SESSION_TOKEN"))
    return None


async def credentials() -> Credentials:
    """The environment's credentials (a Lambda function's role); else a container's, refreshed five minutes before
    they expire; else, on a developer's machine, whatever the AWS command line signs in with."""
    global _held
    if _held and _held.expires - time.time() > 300:
        return _held
    env = os.environ
    if found := from_environment():
        _held = found
    elif relative := env.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"):
        async with httpx2.AsyncClient(timeout=5) as local:  # the task's own credentials endpoint
            found = (await local.get(f"http://169.254.170.2{relative}")).json()
        expires = datetime.fromisoformat(found["Expiration"].replace("Z", "+00:00")).timestamp()
        _held = Credentials(found["AccessKeyId"], found["SecretAccessKey"], found.get("Token"), expires)
    else:
        process = await asyncio.create_subprocess_exec(
            "aws", "configure", "export-credentials", "--format", "process",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        out, _ = await process.communicate()
        if process.returncode:
            raise NoCredentials("no AWS credentials")
        found = json.loads(out)
        when = found.get("Expiration")
        expires = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() if when else float("inf")
        _held = Credentials(found["AccessKeyId"], found["SecretAccessKey"], found.get("SessionToken"), expires)
    return _held


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def _scope_key(secret: str, day: str, region: str, service: str) -> bytes:
    key = _hmac(f"AWS4{secret}".encode(), day)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    return key


def _canonical_query(params: dict[str, str]) -> str:
    return "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items()))


def _signature(canonical: str, stamp: str, scope: str, creds: Credentials) -> str:
    day, region, service, _ = scope.split("/")
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    return hmac.new(_scope_key(creds.secret, day, region, service), to_sign.encode(), hashlib.sha256).hexdigest()


def signed_headers(
    method: str,
    url: str,
    region: str,
    service: str,
    creds: Credentials,
    body: bytes,
    now: datetime,
    extra: dict[str, str] | None = None,
):
    """The headers that sign a request with Signature Version 4. `extra` headers (lower-case names) are signed too."""
    parts = urlsplit(url)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    payload = hashlib.sha256(body).hexdigest()
    headers = {**(extra or {}), "host": parts.netloc, "x-amz-content-sha256": payload, "x-amz-date": stamp}
    if creds.token:
        headers["x-amz-security-token"] = creds.token
    names = ";".join(sorted(headers))
    query = _canonical_query(dict(parse_qsl(parts.query, keep_blank_values=True)))
    canonical = "\n".join(
        [method, parts.path or "/", query, *(f"{k}:{headers[k]}" for k in sorted(headers)), "", names, payload]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    signature = _signature(canonical, stamp, scope, creds)
    authorization = f"AWS4-HMAC-SHA256 Credential={creds.key}/{scope}, SignedHeaders={names}, Signature={signature}"
    return {**headers, "authorization": authorization}


def presigned(
    url: str,
    params: dict[str, str],
    region: str,
    service: str,
    creds: Credentials,
    now: datetime,
    *,
    method: str = "GET",
    expires: int = 300,
    headers: dict[str, str] | None = None,
    payload: str | None = None,
) -> str:
    """An address signed in its query string, good for `expires` seconds: how a WebSocket, an upload from a browser
    and the database's token are signed. `headers` (lower-case names) must then be sent exactly as given."""
    parts = urlsplit(url)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{day}/{region}/{service}/aws4_request"
    signed = {**(headers or {}), "host": parts.netloc}
    query = {
        **params,
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{creds.key}/{scope}",
        "X-Amz-Date": stamp,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": ";".join(sorted(signed)),
    }
    if creds.token:
        query["X-Amz-Security-Token"] = creds.token
    canonical_query = _canonical_query(query)
    canonical = "\n".join(
        [method, parts.path or "/", canonical_query, *(f"{k}:{signed[k]}" for k in sorted(signed)), ""]
        + [";".join(sorted(signed)), payload or hashlib.sha256(b"").hexdigest()]
    )
    signature = _signature(canonical, stamp, scope, creds)
    return f"{parts.scheme}://{parts.netloc}{parts.path}?{canonical_query}&X-Amz-Signature={signature}"


def database_token(host: str, port: int, user: str, region: str, creds: Credentials, now: datetime) -> str:
    """The password for one sign-in to an Aurora database with IAM authentication, good for 15 minutes."""
    asked = {"Action": "connect", "DBUser": user}
    return presigned(f"https://{host}:{port}/", asked, region, "rds-db", creds, now, expires=900).removeprefix(
        "https://"
    )


def secret(name: str, region: str, creds: Credentials | None = None) -> str:
    """One secret's text from Secrets Manager. Read before the app, and so before any event loop, exists."""
    creds = creds or from_environment()
    if not creds:
        raise NoCredentials("no AWS credentials in the environment")
    url = f"https://secretsmanager.{region}.amazonaws.com/"
    body = json.dumps({"SecretId": name}).encode()
    headers = signed_headers("POST", url, region, "secretsmanager", creds, body, datetime.now(UTC))
    headers |= {"content-type": "application/x-amz-json-1.1", "x-amz-target": "secretsmanager.GetSecretValue"}
    asked = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310 a fixed https address
    with urllib.request.urlopen(asked, timeout=10) as answer:  # noqa: S310
        return json.load(answer)["SecretString"]
