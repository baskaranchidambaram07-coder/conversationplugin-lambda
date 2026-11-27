"""Speech on AWS (M11), in the deployment's own region (docs/voice.md). Amazon Transcribe hears the visitor: their
browser speaks to its streaming WebSocket directly, through an address signed here, because a Lambda function cannot
hold a socket open (docs/lambda-plan.md, 3.2). Amazon Polly reads the answer. No AWS library: requests are signed in
ucp.aws, and the frames Transcribe's socket speaks are written out below for the stand-in the tests use.
"""

import json
import struct
import zlib
from datetime import UTC, datetime

import httpx2

from ucp.aws import NoCredentials, credentials, presigned, signed_headers
from ucp.speech import SpeechUnavailable

# Each language: Transcribe's code, then Polly's neural voice and Polly's code (docs/voice.md, section 4.3).
LANGUAGES = {
    "en-GB": ("en-GB", "Amy", "en-GB"),
    "en-US": ("en-US", "Joanna", "en-US"),
    "en-AU": ("en-AU", "Olivia", "en-AU"),
    "en-IN": ("en-IN", "Kajal", "en-IN"),
    "en-IE": ("en-IE", "Niamh", "en-IE"),
    "en-NZ": ("en-NZ", "Aria", "en-NZ"),
    "en-ZA": ("en-ZA", "Ayanda", "en-ZA"),
    "ar-AE": ("ar-AE", "Hala", "ar-AE"),
    "de-DE": ("de-DE", "Vicki", "de-DE"),
    "es-ES": ("es-ES", "Lucia", "es-ES"),
    "es-US": ("es-US", "Lupe", "es-US"),
    "fr-CA": ("fr-CA", "Gabrielle", "fr-CA"),
    "fr-FR": ("fr-FR", "Lea", "fr-FR"),
    "hi-IN": ("hi-IN", "Kajal", "hi-IN"),
    "it-IT": ("it-IT", "Bianca", "it-IT"),
    "ja-JP": ("ja-JP", "Kazuha", "ja-JP"),
    "ko-KR": ("ko-KR", "Seoyeon", "ko-KR"),
    "nl-NL": ("nl-NL", "Laura", "nl-NL"),
    "pt-BR": ("pt-BR", "Camila", "pt-BR"),
    "pt-PT": ("pt-PT", "Ines", "pt-PT"),
    "zh-CN": ("zh-CN", "Zhiyu", "cmn-CN"),
}
LINK_SECONDS = 60  # how long a visitor's browser has to open the socket an address names


# AWS's event-stream framing: a prelude (total and header lengths) and its CRC, the headers, the payload, a CRC.
# The chat frames its audio the same way (web/widget/src/voice/eventstream.ts).


def frame(headers: dict[str, str], payload: bytes) -> bytes:
    encoded = b"".join(
        bytes([len(name)]) + name.encode() + b"\x07" + struct.pack(">H", len(value)) + value.encode()
        for name, value in headers.items()
    )
    prelude = struct.pack(">II", 16 + len(encoded) + len(payload), len(encoded))
    body = prelude + struct.pack(">I", zlib.crc32(prelude)) + encoded + payload
    return body + struct.pack(">I", zlib.crc32(body))


def unframe(message: bytes) -> tuple[dict[str, str], bytes]:
    """The string headers and the payload of one frame; anything malformed raises ValueError."""
    total, length = struct.unpack(">II", message[:8])
    if total != len(message) or zlib.crc32(message[:-4]) != struct.unpack(">I", message[-4:])[0]:
        raise ValueError("a damaged event-stream frame")
    headers: dict[str, str] = {}
    at, end = 12, 12 + length
    while at < end:
        size = message[at]
        name = message[at + 1 : at + 1 + size].decode()
        at += 1 + size
        if message[at] != 7:  # Transcribe sends only string headers
            raise ValueError("an event-stream header that is not a string")
        (value_size,) = struct.unpack(">H", message[at + 1 : at + 3])
        headers[name] = message[at + 3 : at + 3 + value_size].decode()
        at += 3 + value_size
    return headers, message[end:-4]


AUDIO = {":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event"}


class Transcribe:
    """Lets a visitor's browser speak to Amazon Transcribe's streaming WebSocket: the address fixes the language and
    the audio's format, and carries a signature only this deployment's role can make."""

    def __init__(self, region: str):
        self.region = region
        self.origin = f"wss://transcribestreaming.{region}.amazonaws.com:8443"

    async def link(self, language: str) -> str:
        params = {"language-code": LANGUAGES[language][0], "media-encoding": "pcm", "sample-rate": "16000"}
        try:
            creds = await credentials()
        except NoCredentials as error:
            raise SpeechUnavailable(str(error)) from error
        address = f"{self.origin}/stream-transcription-websocket"
        return presigned(address, params, self.region, "transcribe", creds, datetime.now(UTC), expires=LINK_SECONDS)


class Polly:
    """Reads a piece of an answer aloud with Amazon Polly's neural voices, as an MP3."""

    def __init__(self, region: str, client: httpx2.AsyncClient, endpoint: str | None = None):
        self.region, self.client = region, client
        self.endpoint = endpoint or f"https://polly.{region}.amazonaws.com"  # another for tests

    async def speak(self, text: str, language: str) -> bytes | None:
        _, voice, code = LANGUAGES[language]
        body = json.dumps(
            {"Engine": "neural", "LanguageCode": code, "OutputFormat": "mp3", "SampleRate": "24000", "Text": text,
             "TextType": "text", "VoiceId": voice}
        ).encode()  # fmt: skip
        url = f"{self.endpoint}/v1/speech"
        try:
            creds = await credentials()
        except NoCredentials as error:
            raise SpeechUnavailable(str(error)) from error
        headers = signed_headers("POST", url, self.region, "polly", creds, body, datetime.now(UTC))
        reply = await self.client.post(url, content=body, headers={**headers, "content-type": "application/json"})
        if reply.status_code != 200:
            raise SpeechUnavailable(f"Polly answered {reply.status_code}: {reply.text[:200]}")
        return reply.content
