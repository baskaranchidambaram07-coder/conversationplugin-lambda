"""Attachments through the gateway (M10; docs/lambda-plan.md, 3.1): asked for, sent to the bucket, checked and scanned
there, kept, sent with a question to the fake PF, downloaded only by their owner and only as a download, and never a
PF identifier on the way back. The bucket and its scan are the stand-in in fakes3.py."""

import asyncio
import secrets
from urllib.parse import urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from fakes3 import infected_word_document
from tests import test_turns
from tests.test_files import DOCX, JPEG, PDF, PNG
from tests.test_public import PUBLIC, document
from tests.test_turns import PF_ID, Visitor, events, settings_for, wait_for
from ucp.gateway import api
from ucp.gateway.app import create_app
from ucp.store import Store
from ucp.widgets import seed

gateway = test_turns.gateway  # the same fixture
BASE = "https://chat.example.net"


@pytest.fixture
def attaching(database_url):
    """A widget that takes attachments, and one that does not."""
    ids = {"on": f"w_{secrets.token_hex(4)}", "off": f"w_{secrets.token_hex(4)}"}
    documents = {
        ids["on"]: document(agent_profile="fake", public={**PUBLIC, "attachments_enabled": True}),
        ids["off"]: document(agent_profile="fake"),
    }

    async def publish():
        engine = create_async_engine(database_url)
        await seed(Store(engine), documents)
        await engine.dispose()

    asyncio.run(publish())
    return ids


def ask_to_upload(visitor: Visitor, conversation: str, name: str, size: int):
    body = {"name": name, "size": size}
    return visitor.client.post(f"/v1/conversations/{conversation}/uploads", json=body, headers=visitor.headers)


def keep(visitor: Visitor, conversation: str, upload: str, name: str):
    body = {"upload": upload, "name": name}
    return visitor.client.post(f"/v1/conversations/{conversation}/files", json=body, headers=visitor.headers)


def upload(visitor: Visitor, conversation: str, name: str, data: bytes):
    """The three steps the chat takes: ask, send the bytes to the bucket as a browser would, and have it kept.
    Returns the first reply that refuses, or the last one."""
    asked = ask_to_upload(visitor, conversation, name, len(data))
    if asked.status_code != 201:
        return asked
    assert httpx2.put(asked.json()["url"], content=data).status_code == 200
    return keep(visitor, conversation, asked.json()["id"], name)


def ask(visitor: Visitor, conversation: str, text: str, attachments: list[str]):
    body = {"text": text, "client_message_id": f"k_{secrets.token_hex(4)}", "attachments": attachments}
    return visitor.client.post(f"/v1/conversations/{conversation}/messages", json=body, headers=visitor.headers)


def test_files_go_with_the_question_to_the_agent_and_come_back_named_on_it(gateway, attaching, fake_pf):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()
    pdf = upload(visitor, conversation, "Tenancy agreement.pdf", PDF)
    png = upload(visitor, conversation, "../meter reading.png", PNG)
    assert (pdf.status_code, png.status_code) == (201, 201)
    assert png.json() == {
        "type": "file",
        "id": png.json()["id"],
        "name": "meter reading.png",
        "size": len(PNG),
        "content_type": "image/png",
    }

    streamed = events(ask(visitor, conversation, "What do these say?", [pdf.json()["id"], png.json()["id"]]))
    answer = wait_for(visitor, conversation, streamed[0].message_id)

    assert answer.blocks[0].text.endswith("I read Tenancy agreement.pdf, meter reading.png.")  # the agent had them
    received = {item["name"]: item for item in httpx2.get(f"{fake_pf}/_fake/uploads").json().values()}
    assert received["meter reading.png"]["size"] == len(PNG)
    assert received["Tenancy agreement.pdf"]["content_type"] == "application/pdf"
    question = visitor.get(f"/v1/conversations/{conversation}/messages").json()["messages"][0]
    assert [block["type"] for block in question["blocks"]] == ["text", "file", "file"]
    assert [block["name"] for block in question["blocks"][1:]] == ["Tenancy agreement.pdf", "meter reading.png"]
    everything = str(streamed) + str(question) + pdf.text + png.text
    assert not PF_ID.search(everything), "a PF identifier reached the visitor"


def test_the_address_to_upload_to_is_signed_for_that_file_alone_and_names_no_one(gateway, attaching, fake_bucket):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()

    asked = ask_to_upload(visitor, conversation, "lease.pdf", len(PDF)).json()

    address = urlsplit(asked["url"])
    assert asked["expires_in"] == 300 and asked["url"].startswith(fake_bucket.endpoint)
    assert address.path == f"/test-files/incoming/{conversation}/{asked['id']}"  # no name, no visitor, in the address
    assert "X-Amz-SignedHeaders=content-length%3Bhost" in address.query  # only a body of the size given is taken
    assert "X-Amz-Expires=300" in address.query and "not-a-real-secret" not in asked["url"]


def test_a_file_downloads_for_its_owner_only_and_never_opens_in_the_page(gateway, attaching):
    owner, stranger = Visitor(gateway, attaching["on"]), Visitor(gateway, attaching["on"])
    conversation = owner.conversation()
    file = upload(owner, conversation, "Résumé – Zoë.docx", DOCX).json()

    got = owner.get(f"/v1/conversations/{conversation}/files/{file['id']}")
    assert got.status_code == 200 and got.content == DOCX
    assert got.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    saved = "attachment; filename*=UTF-8''R%C3%A9sum%C3%A9%20%E2%80%93%20Zo%C3%AB.docx"
    assert got.headers["content-disposition"] == saved
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-security-policy"].startswith("default-src 'none'")
    assert got.headers["cache-control"] == "no-store"

    assert stranger.get(f"/v1/conversations/{conversation}/files/{file['id']}").json()["code"] == "not_found"
    assert ask_to_upload(stranger, conversation, "a.pdf", len(PDF)).json()["code"] == "not_found"
    assert keep(stranger, conversation, file["id"], "a.docx").json()["code"] == "not_found"


def test_wrong_disguised_oversized_and_unknown_files_are_refused(gateway, attaching, fake_bucket):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()

    # By its name and size, before a byte is sent.
    assert ask_to_upload(visitor, conversation, "page.html", 25).json()["code"] == "invalid_request"
    assert ask_to_upload(visitor, conversation, "big.pdf", 10 * 1024 * 1024 + 1).json()["code"] == "invalid_request"
    assert ask_to_upload(visitor, conversation, "empty.pdf", 0).json()["code"] == "invalid_request"
    # By its own bytes, once they are in the bucket: and what is refused is not left there.
    assert upload(visitor, conversation, "setup.pdf", b"MZ" + b"\x00" * 64).json()["code"] == "invalid_request"
    assert upload(visitor, conversation, "photo.jpg", PNG).json()["code"] == "invalid_request"
    assert not [key for key in fake_bucket.objects if conversation in key]
    assert keep(visitor, conversation, "f_never-sent", "a.pdf").json()["code"] == "invalid_request"

    other = visitor.conversation()
    elsewhere = upload(visitor, other, "a.jpeg", JPEG).json()["id"]
    assert ask(visitor, conversation, "Read it", [elsewhere]).json()["code"] == "invalid_request"  # not in this chat
    assert ask(visitor, conversation, "Read it", ["f_unknown"]).json()["code"] == "invalid_request"
    six = [upload(visitor, conversation, f"{n}.pdf", PDF).json()["id"] for n in range(6)]
    assert ask(visitor, conversation, "Read them", six).status_code == 400  # at most five with one question


def test_a_widget_without_attachments_takes_none(gateway, attaching):
    visitor = Visitor(gateway, attaching["off"])
    conversation = visitor.conversation()

    assert ask_to_upload(visitor, conversation, "a.pdf", len(PDF)).json()["code"] == "forbidden"
    assert keep(visitor, conversation, "f_any", "a.pdf").json()["code"] == "forbidden"
    assert ask(visitor, conversation, "Read it", ["f_any"]).json()["code"] == "forbidden"


def test_no_request_to_the_gateway_takes_a_large_body_now_that_files_go_to_the_bucket(gateway, attaching):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()

    assert upload(visitor, conversation, "fine.pdf", PDF + b"\x00" * (5 * 1024 * 1024)).status_code == 201
    big_question = {"text": "x", "client_message_id": "k_1", "padding": "x" * (100 * 1024)}
    url = f"/v1/conversations/{conversation}/messages"
    assert gateway.post(url, json=big_question, headers=visitor.headers).json()["code"] == "invalid_request"


def test_a_file_carrying_a_virus_is_refused_and_never_kept(gateway, attaching, fake_pf, fake_bucket):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()

    refused = upload(visitor, conversation, "essay.docx", infected_word_document())

    assert (refused.status_code, refused.json()["code"]) == (422, "unsafe_file")
    assert not [key for key in fake_bucket.objects if conversation in key]  # deleted from the bucket
    assert ask(visitor, conversation, "Read it", ["f_any"]).json()["code"] == "invalid_request"  # nothing to send
    assert "essay.docx" not in str(httpx2.get(f"{fake_pf}/_fake/uploads").json())  # PF never had it


def test_a_file_is_kept_only_once_the_scan_says_it_is_clean_and_asking_again_is_safe(
    gateway, attaching, fake_bucket, monkeypatch
):
    monkeypatch.setattr(api, "SCAN_WAIT", 1)
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()
    asked = ask_to_upload(visitor, conversation, "lease.pdf", len(PDF)).json()
    httpx2.put(asked["url"], content=PDF)
    incoming = f"/test-files/incoming/{conversation}/{asked['id']}"

    fake_bucket.verdicts[incoming] = None  # the scan has not finished
    waiting = keep(visitor, conversation, asked["id"], "lease.pdf")
    assert (waiting.status_code, waiting.json()["code"], waiting.json()["retryable"]) == (
        503,
        "assistant_unavailable",
        True,
    )
    assert int(waiting.headers["retry-after"]) == 3 and incoming in fake_bucket.objects  # still waiting there
    assert ask(visitor, conversation, "Read it", [asked["id"]]).json()["code"] == "invalid_request"  # not kept yet

    del fake_bucket.verdicts[incoming]  # the scan finishes: clean
    kept = keep(visitor, conversation, asked["id"], "lease.pdf")
    again = keep(visitor, conversation, asked["id"], "lease.pdf")
    assert kept.status_code == again.status_code == 201 and kept.json() == again.json()
    held = [key for key in fake_bucket.objects if conversation in key]
    assert held == [f"/test-files/files/{conversation}/{asked['id']}"]  # moved from where it waited


def test_a_file_the_scan_cannot_read_or_never_scanned_is_refused(gateway, attaching, fake_bucket):
    visitor = Visitor(gateway, attaching["on"])
    conversation = visitor.conversation()

    def verdict_of(tag: str) -> tuple[str, bool]:
        asked = ask_to_upload(visitor, conversation, "lease.pdf", len(PDF)).json()
        httpx2.put(asked["url"], content=PDF)
        fake_bucket.verdicts[f"/test-files/incoming/{conversation}/{asked['id']}"] = tag
        refused = keep(visitor, conversation, asked["id"], "lease.pdf").json()
        return refused["code"], refused["retryable"]

    assert verdict_of("UNSUPPORTED") == ("unsafe_file", False)  # say, a file locked with a password
    assert verdict_of("FAILED") == ("assistant_unavailable", False)  # attach it again for a new scan
    assert verdict_of("ACCESS_DENIED") == ("assistant_unavailable", False)
    assert not [key for key in fake_bucket.objects if conversation in key]


def test_with_no_bucket_or_none_that_answers_every_file_is_refused(database_url, fake_pf, attaching, fake_bucket):
    nowhere = settings_for(database_url, fake_pf)
    with TestClient(create_app(nowhere), base_url=BASE) as client:
        visitor = Visitor(client, attaching["on"])
        refused = ask_to_upload(visitor, visitor.conversation(), "lease.pdf", len(PDF))
    assert (refused.status_code, refused.json()["code"], refused.json()["retryable"]) == (
        503,
        "assistant_unavailable",
        True,
    )

    with TestClient(create_app(settings_for(database_url, fake_pf, fake_bucket)), base_url=BASE) as client:
        visitor = Visitor(client, attaching["on"])
        conversation = visitor.conversation()
        asked = ask_to_upload(visitor, conversation, "lease.pdf", len(PDF)).json()
        client.app.state.blobs.base = "http://127.0.0.1:9/test-files"  # nothing listens there
        refused = keep(visitor, conversation, asked["id"], "lease.pdf")
    assert (refused.status_code, refused.json()["code"]) == (503, "assistant_unavailable")
