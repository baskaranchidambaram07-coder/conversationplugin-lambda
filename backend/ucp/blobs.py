"""Attached files in S3 (docs/lambda-plan.md, L4). A visitor's browser uploads a file straight to the bucket through an
address signed here, GuardDuty Malware Protection scans it there and tags it with its verdict, and only a file tagged
clean is kept. It fails closed: no verdict, no file.

Keys: `incoming/CONVERSATION/FILE` while a file waits for its verdict (the bucket deletes what is left there after a
day), `files/CONVERSATION/FILE` once it is kept. No AWS library: requests are signed in ucp.aws.
"""

import re
from datetime import UTC, datetime
from typing import Literal

import httpx2

from ucp import aws

VERDICT = "GuardDutyMalwareScanStatus"  # the tag GuardDuty writes on a scanned object
Verdict = Literal["clean", "unsafe", "failed", "missing"]
_VERDICTS: dict[str, Verdict] = {"NO_THREATS_FOUND": "clean", "THREATS_FOUND": "unsafe", "UNSUPPORTED": "unsafe"}


class BlobsUnavailable(Exception):
    """The bucket could not be reached, or refused. `detail` is for our logs only."""


class Blobs:
    def __init__(self, bucket: str, region: str, client: httpx2.AsyncClient, endpoint: str | None = None):
        self.bucket, self.region, self.client = bucket, region, client
        # AWS names the bucket in the host; the stand-in for tests (backend/fakes3.py) takes it in the path.
        self.base = f"{endpoint.rstrip('/')}/{bucket}" if endpoint else f"https://{bucket}.s3.{region}.amazonaws.com"

    @property
    def origin(self) -> str:
        """Where a browser sends an upload, for the chat page's content policy."""
        return "/".join(self.base.split("/")[:3])

    async def upload_address(self, key: str, size: int, seconds: int = 300) -> str:
        """An address a browser may PUT exactly `size` bytes to, once, within `seconds`."""
        creds = await aws.credentials()
        signed = {"content-length": str(size)}
        return aws.presigned(
            f"{self.base}/{key}", {}, self.region, "s3", creds, _now(),
            method="PUT", expires=seconds, headers=signed, payload=aws.UNSIGNED,
        )  # fmt: skip

    async def _call(self, method: str, key: str, query: str = "", body: bytes = b"", extra: dict | None = None):
        url = f"{self.base}/{key}{query}"
        headers = aws.signed_headers(method, url, self.region, "s3", await aws.credentials(), body, _now(), extra)
        try:
            return await self.client.request(method, url, content=body, headers=headers)
        except httpx2.HTTPError as error:
            raise BlobsUnavailable(type(error).__name__) from error

    async def get(self, key: str) -> bytes | None:
        """The object's bytes, or None if there is none."""
        reply = await self._call("GET", key)
        if reply.status_code == 404:
            return None
        if reply.status_code != 200:
            raise BlobsUnavailable(f"GET answered {reply.status_code}")
        return reply.content

    async def put(self, key: str, data: bytes) -> None:
        reply = await self._call("PUT", key, body=data)
        if reply.status_code != 200:
            raise BlobsUnavailable(f"PUT answered {reply.status_code}")

    async def keep(self, incoming: str, kept: str) -> None:
        """Moves a clean file to where files are kept."""
        reply = await self._call("PUT", kept, extra={"x-amz-copy-source": f"/{self.bucket}/{incoming}"})
        if reply.status_code != 200 or b"<Error>" in reply.content:  # a copy can fail with a 200
            raise BlobsUnavailable(f"copy answered {reply.status_code}")
        await self.delete(incoming)

    async def delete(self, key: str) -> None:
        reply = await self._call("DELETE", key)
        if reply.status_code not in (200, 204):
            raise BlobsUnavailable(f"DELETE answered {reply.status_code}")

    async def verdict(self, key: str) -> Verdict | None:
        """What the scan found: clean, unsafe (malware, or a file it cannot read), failed, or None while it runs.
        Missing when there is no such object."""
        reply = await self._call("GET", key, "?tagging")
        if reply.status_code == 404:
            return "missing"
        if reply.status_code != 200:
            raise BlobsUnavailable(f"tagging answered {reply.status_code}")
        tags = dict(re.findall(r"<Key>([^<]+)</Key>\s*<Value>([^<]*)</Value>", reply.text))
        if VERDICT not in tags:
            return None
        return _VERDICTS.get(tags[VERDICT], "failed")  # ACCESS_DENIED and FAILED: the scan did not happen


def _now() -> datetime:
    return datetime.now(UTC)
