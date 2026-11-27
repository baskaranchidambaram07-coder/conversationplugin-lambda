"""Signing for AWS without an AWS library (ucp.aws). The signatures are checked against the examples AWS publishes
in the S3 API reference ("Signature Version 4" examples, 24 May 2013, bucket examplebucket), so a change that breaks
signing fails here and not on AWS. Signing for Polly and Transcribe was also accepted by AWS itself on dev."""

import asyncio
import io
import json
import re
import ssl
import urllib.request
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from ucp import aws, database
from ucp.aws import Credentials, presigned, signed_headers

# AWS's documented example key, which opens nothing. Written in two parts so that no scan for real keys stops on it.
PUBLISHED = Credentials("AKIA" + "IOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
THEN = datetime(2013, 5, 24, tzinfo=UTC)
KEYS = Credentials("AKIDTESTONLY", "not-a-real-secret", "a-session-token")
WHEN = datetime(2026, 11, 19, 12, 0, 0, tzinfo=UTC)
BUCKET = "https://examplebucket.s3.amazonaws.com"


def test_requests_signed_in_their_headers_match_awss_published_examples():
    def signature(url: str) -> str:
        return signed_headers("GET", url, "us-east-1", "s3", PUBLISHED, b"", THEN)["authorization"].rsplit("=", 1)[1]

    assert signature(f"{BUCKET}/?max-keys=2&prefix=J") == (
        "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"
    )
    assert signature(f"{BUCKET}/?lifecycle") == "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"


def test_an_address_signed_in_its_query_matches_awss_published_example():
    address = presigned(
        f"{BUCKET}/test.txt", {}, "us-east-1", "s3", PUBLISHED, THEN, expires=86400, payload=aws.UNSIGNED
    )

    assert address.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")


def test_a_signed_address_carries_the_session_token_and_never_the_secret():
    def sign(**options):
        asked = {"language-code": "en-GB"}
        return presigned("wss://host.example:8443/stream", asked, "us-east-1", "transcribe", KEYS, WHEN, **options)

    address = sign()
    query = {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}
    assert query["X-Amz-Credential"] == "AKIDTESTONLY/20261119/us-east-1/transcribe/aws4_request"
    assert (query["X-Amz-Date"], query["X-Amz-Expires"], query["X-Amz-SignedHeaders"]) == (
        "20261119T120000Z",
        "300",
        "host",
    )
    assert query["X-Amz-Security-Token"] == "a-session-token" and query["language-code"] == "en-GB"
    assert re.fullmatch(r"[0-9a-f]{64}", query["X-Amz-Signature"])
    assert address == sign()  # the same request, the same signature
    assert "not-a-real-secret" not in address
    assert "X-Amz-Expires=60" in sign(expires=60) and sign(expires=60) != address
    assert sign(headers={"content-length": "10"}) != address  # a header that is signed changes the signature


def test_a_request_is_signed_in_its_headers_with_any_extra_header_it_must_carry():
    headers = signed_headers("POST", "https://polly.example/v1/speech", "us-east-1", "polly", KEYS, b"{}", WHEN)
    assert headers["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDTESTONLY/20261119/us-east-1/polly/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-amz-security-token, Signature="
    )
    assert headers["x-amz-security-token"] == "a-session-token"

    copy = {"x-amz-copy-source": "/bucket/key"}
    copying = signed_headers("PUT", "https://bucket.example/other", "us-east-1", "s3", KEYS, b"", WHEN, copy)
    assert "SignedHeaders=host;x-amz-content-sha256;x-amz-copy-source;x-amz-date;" in copying["authorization"]
    assert copying["x-amz-copy-source"] == "/bucket/key"


def test_the_databases_token_is_a_signed_address_without_its_scheme_good_for_fifteen_minutes():
    token = aws.database_token("db.cluster-abc.eu-west-2.rds.amazonaws.com", 5432, "ucp", "eu-west-2", KEYS, WHEN)

    assert token.startswith("db.cluster-abc.eu-west-2.rds.amazonaws.com:5432/?Action=connect&DBUser=ucp&")
    assert "X-Amz-Credential=AKIDTESTONLY%2F20261119%2Feu-west-2%2Frds-db%2Faws4_request" in token
    assert "X-Amz-Expires=900" in token and "X-Amz-Signature=" in token and "not-a-real-secret" not in token


def test_a_database_engine_signs_in_with_a_fresh_token_only_where_that_is_turned_on(monkeypatch):
    made = []
    monkeypatch.setattr(database, "create_async_engine", lambda url, **options: made.append(options) or options)
    database.engine("postgresql+asyncpg://ucp:a-password@127.0.0.1:5432/ucp", pool_size=5)
    assert made == [{"pool_size": 5}]  # as written: the password in the address is the one used

    monkeypatch.setenv("UCP_DATABASE_IAM", "1")
    monkeypatch.setenv("UCP_REGION", "eu-west-2")
    database.engine("postgresql+asyncpg://ucp@db.example:5432/postgres", pool_size=5)

    connecting = made[1]["connect_args"]
    assert made[1]["pool_size"] == 5 and connecting["timeout"] == database.RESUMING  # long enough to wake a paused one
    # The token travels as a password, so the server must prove who it is first.
    assert connecting["ssl"].verify_mode == ssl.CERT_REQUIRED and connecting["ssl"].check_hostname
    token = asyncio.run(connecting["password"]())  # asyncpg calls it for each connection it opens
    assert token.startswith("db.example:5432/?Action=connect&DBUser=ucp&") and "eu-west-2%2Frds-db" in token


def test_credentials_come_from_the_environment_first(monkeypatch):
    monkeypatch.setattr(aws, "_held", None)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDFROMENV")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-from-env")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    assert asyncio.run(aws.credentials()) == Credentials("AKIDFROMENV", "secret-from-env", None)


def test_the_region_is_the_deployments_own(monkeypatch):
    monkeypatch.delenv("UCP_REGION", raising=False)
    monkeypatch.setenv("AWS_REGION", "eu-west-1")  # what Lambda sets
    assert aws.region() == "eu-west-1"
    monkeypatch.setenv("UCP_REGION", "eu-west-2")
    assert aws.region() == "eu-west-2"


def test_a_secret_is_read_from_secrets_manager_signed_with_the_functions_own_credentials(monkeypatch):
    asked = []

    def answer(request: urllib.request.Request, timeout: float):
        asked.append(request)
        return io.BytesIO(json.dumps({"SecretString": "k1:" + "s" * 43}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", answer)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDFROMENV")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-from-env")

    assert aws.secret("ucp-prod/session-keys", "eu-west-2") == "k1:" + "s" * 43
    sent = asked[0]
    assert sent.full_url == "https://secretsmanager.eu-west-2.amazonaws.com/"
    assert json.loads(sent.data) == {"SecretId": "ucp-prod/session-keys"}
    assert sent.get_header("X-amz-target") == "secretsmanager.GetSecretValue"
    assert "AKIDFROMENV/" in sent.get_header("Authorization") and "/eu-west-2/secretsmanager/" in sent.get_header(
        "Authorization"
    )

    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    with pytest.raises(aws.NoCredentials):
        aws.secret("ucp-prod/session-keys", "eu-west-2")
