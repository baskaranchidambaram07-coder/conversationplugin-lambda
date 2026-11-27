"""Speech on AWS (M11), without AWS: the framing, the address a visitor's browser speaks to, and Polly played by a
local stand-in. The stand-in for Transcribe's socket (faketranscribe.py) is spoken to here the way the chat speaks to
the real one. The signing itself is checked in test_aws.py, and was accepted by AWS on dev."""

import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from websockets.asyncio.client import connect

import faketranscribe
from tests.test_speech import LOUD, QUIET
from ucp import aws
from ucp.aws_speech import AUDIO, LANGUAGES, LINK_SECONDS, Polly, Transcribe, frame, unframe
from ucp.protocol import VOICE_LANGUAGES
from ucp.speech import FakeSpeech, SpeechUnavailable


def test_every_voice_language_has_a_transcribe_code_and_a_polly_voice():
    assert set(LANGUAGES) == set(VOICE_LANGUAGES)
    assert LANGUAGES["zh-CN"] == ("zh-CN", "Zhiyu", "cmn-CN")  # Polly names Mandarin its own way


def test_event_stream_frames_go_there_and_back_and_damage_is_noticed():
    message = frame(AUDIO, b"\x01\x02")
    assert unframe(message) == (AUDIO, b"\x01\x02")
    with pytest.raises(ValueError):
        unframe(message[:-1] + bytes([message[-1] ^ 1]))
    assert unframe(frame({}, b"")) == ({}, b"")


def test_a_frame_is_byte_for_byte_what_the_chat_must_send():
    # The same bytes are the expected value in the chat's own test (web/widget/tests/voice/eventstream.test.ts).
    headers = (
        "0d3a636f6e74656e742d747970650700186170706c69636174696f6e2f6f637465742d73747265616d"
        "0b3a6576656e742d7479706507000a417564696f4576656e74"
        "0d3a6d6573736167652d747970650700056576656e74"
    )
    assert frame(AUDIO, b"\x01\x02").hex() == f"0000006a00000058d3106943{headers}0102bbc05c18"
    assert frame(AUDIO, b"").hex() == f"0000006800000058a9d03a23{headers}5cc64095"  # the frame that ends the stream


def test_the_address_a_browser_speaks_to_is_signed_for_one_language_and_a_minute():
    address = asyncio.run(Transcribe("eu-west-2").link("zh-CN"))

    parts = urlsplit(address)
    query = {name: values[0] for name, values in parse_qs(parts.query).items()}
    assert f"{parts.scheme}://{parts.netloc}" == "wss://transcribestreaming.eu-west-2.amazonaws.com:8443"
    assert parts.path == "/stream-transcription-websocket"
    assert (query["language-code"], query["media-encoding"], query["sample-rate"]) == ("zh-CN", "pcm", "16000")
    assert query["X-Amz-Expires"] == str(LINK_SECONDS) == "60"
    assert query["X-Amz-Credential"].endswith("/eu-west-2/transcribe/aws4_request")
    assert "not-a-real-secret" not in address


def test_with_no_credentials_there_is_no_address(monkeypatch):
    async def none():
        raise aws.NoCredentials("no AWS credentials")

    monkeypatch.setattr("ucp.aws_speech.credentials", none)
    with pytest.raises(SpeechUnavailable):
        asyncio.run(Transcribe("eu-west-2").link("en-GB"))


def spoken(language: str, audio: list[bytes]) -> list[tuple[str, bool]]:
    """Speaks to the stand-in as the chat does: framed audio, then the empty frame that ends it."""

    async def run():
        fake = FakeSpeech(faketranscribe.start())
        heard = []
        async with connect(await fake.link(language)) as socket:
            for chunk in audio:
                await socket.send(frame(AUDIO, chunk))
            await socket.send(frame(AUDIO, b""))
            async for message in socket:
                headers, payload = unframe(message)
                assert headers[":event-type"] == "TranscriptEvent"
                result = json.loads(payload)["Transcript"]["Results"][0]
                heard.append((result["Alternatives"][0]["Transcript"], result["IsPartial"]))
        return heard

    return asyncio.run(run())


def test_the_stand_in_hears_word_by_word_then_whole_as_transcribe_does():
    heard = spoken("en-GB", [LOUD] * 8 + [QUIET] * 2)

    assert heard[0] == ("When", True) and ("When does the", True) in heard
    assert heard[-1] == ("When does the library open?", False)
    assert spoken("hi-IN", [LOUD])[-1] == ("पुस्तकालय कब खुलता है?", False)
    assert spoken("en-GB", [QUIET] * 3) == [("", False)]  # silence: nothing heard


def test_polly_reads_with_the_languages_neural_voice_and_a_refusal_means_unavailable():
    sent = []

    def stand_in(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        if json.loads(request.content)["VoiceId"] == "Kajal":
            return httpx2.Response(200, content=b"ID3 an mp3")
        return httpx2.Response(403, json={"Message": "not authorized"})

    async def run(language: str):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(stand_in)) as client:
            return await Polly("us-east-1", client, "https://polly.test").speak("नमस्ते", language)

    assert asyncio.run(run("hi-IN")) == b"ID3 an mp3"
    assert json.loads(sent[0].content) == {
        "Engine": "neural",
        "LanguageCode": "hi-IN",
        "OutputFormat": "mp3",
        "SampleRate": "24000",
        "Text": "नमस्ते",
        "TextType": "text",
        "VoiceId": "Kajal",
    }
    assert sent[0].headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDTESTONLY/")
    with pytest.raises(SpeechUnavailable, match="403"):
        asyncio.run(run("en-GB"))
