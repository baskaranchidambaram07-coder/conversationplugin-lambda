"""Voice through the gateway (M11; docs/lambda-plan.md, 3.2): consent, the link that lets a visitor's browser speak to
the speech service and the limits on it, and answers read aloud. Speech is the fake service: its listening happens in
a stand-in for the service's socket (test_aws_speech.py speaks to it), and it speaks silence."""

import asyncio
import base64
import logging
import secrets
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_public import PUBLIC, document
from tests.test_turns import Visitor, events, settings_for, wait_for
from ucp.gateway.app import create_app
from ucp.store import Store, files, messages, voice_consents
from ucp.widgets import seed

BASE = "https://chat.example.net"
HEARS_AT = "ws://127.0.0.1:8320"  # where the stand-in would listen; these tests only read the address
VOICE = {**PUBLIC, "voice_enabled": True, "voice_languages": ["en-GB", "hi-IN"]}


@pytest.fixture
def speaking(database_url):
    """Widgets with voice on, with it off, and with room for one listener at a time."""
    ids = {name: f"w_{secrets.token_hex(4)}" for name in ("on", "off", "one")}
    documents = {
        ids["on"]: document(agent_profile="fake", public=VOICE),
        ids["off"]: document(agent_profile="fake"),
        ids["one"]: document(
            tenant_id=f"t_{secrets.token_hex(4)}",
            agent_profile="fake",
            public=VOICE,
            limits={"concurrent_listeners": 1},
        ),
    }

    async def publish():
        engine = create_async_engine(database_url)
        await seed(Store(engine), documents)
        await engine.dispose()

    asyncio.run(publish())
    return ids


def gateway_with(database_url, fake_pf, **settings):
    settings = replace(settings_for(database_url, fake_pf), listen_endpoint=HEARS_AT, **settings)
    return TestClient(create_app(settings), base_url=BASE)


@pytest.fixture
def voiced(database_url, fake_pf):
    with gateway_with(database_url, fake_pf, speech="fake") as client:
        yield client


def consent(visitor: Visitor, engine: str = "service"):
    return visitor.client.post("/v1/voice/consent", json={"version": 1, "engine": engine}, headers=visitor.headers)


def link(visitor: Visitor, language: str = "en-GB", **headers):
    asked = {**visitor.headers, **headers}
    return visitor.client.post("/v1/voice/listen", json={"language": language}, headers=asked)


def test_a_visitor_who_consented_is_given_somewhere_to_speak_and_nothing_of_it_is_kept(
    voiced, speaking, database_url, caplog
):
    visitor = Visitor(voiced, speaking["on"])
    assert consent(visitor).status_code == 204
    kept_before = asyncio.run(_counts(database_url))
    caplog.set_level(logging.INFO)

    given = link(visitor, "hi-IN")

    assert given.status_code == 200 and given.json()["expires_in"] == 60
    address = urlsplit(given.json()["url"])
    assert f"{address.scheme}://{address.netloc}{address.path}" == f"{HEARS_AT}/stream-transcription-websocket"
    asked = {name: values[0] for name, values in parse_qs(address.query).items()}
    assert asked == {"language-code": "hi-IN", "media-encoding": "pcm", "sample-rate": "16000"}
    assert asyncio.run(_counts(database_url)) == kept_before  # no message, no file: the gateway hears nothing
    assert given.json()["url"] not in caplog.text  # an address someone could speak to is never logged


def test_on_aws_the_link_is_an_address_at_transcribe_signed_for_this_utterance(database_url, fake_pf, speaking):
    with gateway_with(database_url, fake_pf, speech="aws", region="eu-west-2") as client:
        visitor = Visitor(client, speaking["on"])
        consent(visitor)
        address = link(visitor).json()["url"]

    assert address.startswith("wss://transcribestreaming.eu-west-2.amazonaws.com:8443/stream-transcription-websocket?")
    assert "language-code=en-GB" in address and "X-Amz-Expires=60" in address and "X-Amz-Signature=" in address
    assert "not-a-real-secret" not in address  # only a signature travels, never the key that made it


def test_consent_is_recorded_once_given_and_only_where_voice_is_on(voiced, speaking, database_url):
    visitor = Visitor(voiced, speaking["on"])
    assert consent(visitor, "device").status_code == 204
    # Consent to the device's own recogniser is not consent to our speech service.
    assert link(visitor).json()["code"] == "forbidden"
    assert consent(visitor).status_code == 204
    assert link(visitor).status_code == 200
    rows = asyncio.run(_consents(database_url, speaking["on"]))
    assert ("anonymous", 1, "device") in rows and ("anonymous", 1, "service") in rows

    quiet = Visitor(voiced, speaking["off"])
    assert consent(quiet).status_code == 403
    assert consent(Visitor(voiced, speaking["on"]), "google").status_code == 400


def test_no_link_for_other_sites_ended_sessions_languages_not_offered_or_a_widget_without_voice(voiced, speaking):
    visitor = Visitor(voiced, speaking["on"])
    consent(visitor)

    assert link(visitor, origin="https://evil.example").json()["code"] == "forbidden"
    assert link(visitor, authorization="Bearer s_not-a-session").json()["code"] == "session_expired"
    assert link(visitor, "fr-FR").json()["code"] == "forbidden"  # a language, but not one this widget offers
    assert link(visitor, "tlh").status_code == 400  # not a language at all
    assert link(Visitor(voiced, speaking["off"])).json()["code"] == "forbidden"


def test_a_tenant_has_so_many_visitors_speaking_at_once_and_a_visitor_speaks_so_often(voiced, speaking):
    first, second = Visitor(voiced, speaking["one"]), Visitor(voiced, speaking["one"])
    consent(first), consent(second)
    assert link(first).status_code == 200  # the tenant's one listener, for the ten seconds a link counts
    refused = link(second)
    assert refused.status_code == 429 and 1 <= int(refused.headers["retry-after"]) <= 10

    chatty = Visitor(voiced, speaking["on"])
    consent(chatty)
    codes = [link(chatty).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def test_without_a_speech_service_voice_is_unavailable_and_the_chat_falls_back(database_url, fake_pf, speaking):
    with gateway_with(database_url, fake_pf, speech="none") as client:
        visitor = Visitor(client, speaking["on"])
        consent(visitor)
        error = link(visitor).json()
        assert (error["code"], error["retryable"]) == ("assistant_unavailable", True)


def test_an_answer_asked_with_speak_is_read_aloud_in_order_after_its_text_and_names_what_it_does_not_read(
    voiced, speaking
):
    visitor = Visitor(voiced, speaking["on"])
    conversation = visitor.conversation()
    streamed = events(_ask(visitor, conversation, "How does HTTPS work? [long]", "en-GB"))

    speech = [event for event in streamed if event.type == "speech.audio"]
    assert [event.part for event in speech] == list(range(len(speech))) and len(speech) > 3
    said = " ".join(event.text for event in speech)
    assert "There is a table in the chat." in said and "|" not in said and "```" not in said
    assert all(base64.b64decode(event.audio)[:4] == b"RIFF" for event in speech)
    kinds = [event.type for event in streamed]
    assert kinds.index("message.completed") < len(kinds) - 1 or kinds[-1] == "speech.audio"
    first_text = kinds.index("content_block.delta")
    assert kinds.index("speech.audio") > first_text  # a piece is read only after its words are on screen
    answer = wait_for(visitor, conversation, streamed[0].message_id)
    assert answer.status == "complete" and answer.blocks[0].text  # the text answer is whole, as ever


def test_a_voice_that_fails_leaves_the_text_whole_and_hands_each_piece_to_the_browser(voiced, speaking):
    class Broken:
        async def speak(self, text, language):
            raise ConnectionError("the speech service is down")

    voiced.app.state.speaker = Broken()
    visitor = Visitor(voiced, speaking["on"])
    conversation = visitor.conversation()
    streamed = events(_ask(visitor, conversation, "Hello", "en-GB"))
    speech = [event for event in streamed if event.type == "speech.audio"]
    assert speech and all(event.audio is None for event in speech)
    assert "message.completed" in [event.type for event in streamed]


def test_speak_is_ignored_where_the_widget_does_not_offer_that_language_or_voice_at_all(voiced, speaking):
    for widget, language in ((speaking["on"], "fr-FR"), (speaking["off"], "en-GB")):
        visitor = Visitor(voiced, widget)
        streamed = events(_ask(visitor, visitor.conversation(), "Hello", language))
        assert "speech.audio" not in [event.type for event in streamed]
        assert streamed[-1].type == "message.completed"


def _ask(visitor: Visitor, conversation: str, text: str, speak: str):
    body = {"text": text, "client_message_id": f"k_{secrets.token_hex(4)}", "speak": speak}
    return visitor.client.post(f"/v1/conversations/{conversation}/messages", json=body, headers=visitor.headers)


async def _counts(database_url: str) -> tuple[int, int]:
    engine = create_async_engine(database_url)
    async with engine.connect() as db:
        counted = [(await db.execute(select(func.count()).select_from(table))).scalar() for table in (messages, files)]
    await engine.dispose()
    return tuple(counted)


async def _consents(database_url: str, widget_id: str) -> list[tuple]:
    engine = create_async_engine(database_url)
    async with engine.connect() as db:
        query = select(voice_consents.c.user_kind, voice_consents.c.version, voice_consents.c.engine).where(
            voice_consents.c.widget_id == widget_id
        )
        rows = [tuple(row) for row in await db.execute(query)]
    await engine.dispose()
    return rows
