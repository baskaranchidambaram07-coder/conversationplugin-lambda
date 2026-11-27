"""Attached files in the bucket (ucp.blobs): kept, moved, deleted, and the scan's verdict read from the tag GuardDuty
writes, against the stand-in in fakes3.py. Requests are signed as S3 requires, which ucp.aws's own tests check."""

from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from fakes3 import infected_word_document
from tests.test_files import PDF
from ucp.blobs import Blobs, BlobsUnavailable

pytestmark = pytest.mark.anyio


@pytest.fixture
async def blobs(fake_bucket):
    async with httpx2.AsyncClient() as client:
        yield Blobs("test-files", "eu-west-2", client, fake_bucket.endpoint)


async def test_a_file_is_put_read_moved_to_where_files_are_kept_and_deleted(blobs, fake_bucket):
    assert await blobs.get("incoming/c_1/f_1") is None
    await blobs.put("incoming/c_1/f_1", PDF)
    assert await blobs.get("incoming/c_1/f_1") == PDF

    await blobs.keep("incoming/c_1/f_1", "files/c_1/f_1")
    assert await blobs.get("incoming/c_1/f_1") is None and await blobs.get("files/c_1/f_1") == PDF

    await blobs.delete("files/c_1/f_1")
    await blobs.delete("files/c_1/f_1")  # deleting what is not there is not an error
    assert not [key for key in fake_bucket.objects if "/c_1/" in key]  # exactly this test's own


async def test_the_scans_verdict_is_read_from_its_tag_and_anything_but_clean_is_not_clean(blobs, fake_bucket):
    await blobs.put("incoming/c_2/clean", PDF)
    await blobs.put("incoming/c_2/virus", infected_word_document())
    assert await blobs.verdict("incoming/c_2/clean") == "clean"
    assert await blobs.verdict("incoming/c_2/virus") == "unsafe"

    for tag, verdict in {
        None: None,  # not scanned yet
        "UNSUPPORTED": "unsafe",  # a file the scan cannot open is not one we keep
        "ACCESS_DENIED": "failed",
        "FAILED": "failed",
        "SOMETHING_NEW": "failed",  # a value this version does not know is not a pass
    }.items():
        fake_bucket.verdicts["/test-files/incoming/c_2/clean"] = tag
        assert await blobs.verdict("incoming/c_2/clean") == verdict


async def test_the_scan_takes_its_time_and_there_is_no_verdict_until_it_is_done(blobs, fake_bucket):
    fake_bucket.delay = 60
    await blobs.put("incoming/c_3/f", PDF)
    assert await blobs.verdict("incoming/c_3/f") is None


async def test_an_upload_address_is_for_one_file_of_one_size_for_a_few_minutes(blobs, fake_bucket):
    address = await blobs.upload_address("incoming/c_4/f_4", 1234, 300)

    parts = urlsplit(address)
    query = {name: values[0] for name, values in parse_qs(parts.query).items()}
    assert f"{parts.scheme}://{parts.netloc}" == fake_bucket.endpoint == blobs.origin
    assert parts.path == "/test-files/incoming/c_4/f_4"
    assert query["X-Amz-SignedHeaders"] == "content-length;host" and query["X-Amz-Expires"] == "300"
    assert query["X-Amz-Credential"].endswith("/eu-west-2/s3/aws4_request")
    assert "not-a-real-secret" not in address


async def test_on_aws_the_bucket_is_named_in_the_host():
    async with httpx2.AsyncClient() as client:
        blobs = Blobs("ucp-prod-files-1a2b", "eu-west-2", client)
    assert blobs.origin == "https://ucp-prod-files-1a2b.s3.eu-west-2.amazonaws.com"
    assert (await blobs.upload_address("incoming/c/f", 1)).startswith(f"{blobs.origin}/incoming/c/f?")


async def test_a_bucket_that_cannot_be_reached_or_refuses_is_unavailable(fake_bucket):
    async with httpx2.AsyncClient() as client:
        nowhere = Blobs("test-files", "eu-west-2", client, "http://127.0.0.1:9")
        with pytest.raises(BlobsUnavailable):
            await nowhere.get("incoming/c/f")
        with pytest.raises(BlobsUnavailable):
            await nowhere.verdict("incoming/c/f")
        there = Blobs("test-files", "eu-west-2", client, fake_bucket.endpoint)
        assert await there.verdict("incoming/never/there") == "missing"  # no such object: not a failure of the bucket
        with pytest.raises(BlobsUnavailable):
            await there.keep("incoming/never/there", "files/never/there")
