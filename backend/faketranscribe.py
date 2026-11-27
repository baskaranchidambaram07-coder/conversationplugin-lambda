"""A stand-in for Amazon Transcribe's streaming WebSocket, for development and the browser journeys: it speaks the same
event-stream frames (ucp.aws_speech) and hears what ucp.speech.FakeSpeech hears, a fixed question in any voiced audio.
The chat connects to it through the address POST /v1/voice/listen gives when UCP_SPEECH is fake.
"""

import asyncio
import json
import threading
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from ucp.aws_speech import frame, unframe
from ucp.speech import FakeSpeech

EVENT = {":content-type": "application/json", ":event-type": "TranscriptEvent", ":message-type": "event"}


def transcript(text: str, partial: bool) -> bytes:
    """One transcript event, as Transcribe frames it."""
    result = {"Alternatives": [{"Transcript": text}], "IsPartial": partial}
    return frame(EVENT, json.dumps({"Transcript": {"Results": [result]}}).encode())


async def _hear(socket: ServerConnection) -> None:
    language = parse_qs(urlsplit(socket.request.path).query).get("language-code", ["en-GB"])[0]

    async def audio():
        async for message in socket:
            _, payload = unframe(message if isinstance(message, bytes) else message.encode())
            if not payload:  # an empty audio event ends the stream
                return
            yield payload

    heard = ""
    try:
        async for heard in FakeSpeech().listen(audio(), language):
            await socket.send(transcript(heard, partial=True))
        await socket.send(transcript(heard, partial=False))
    except (ConnectionClosed, ValueError):
        pass  # the visitor left, or sent something that is not a frame


def start(port: int = 0) -> str:
    """Runs the stand-in on its own thread; returns its address, ws://127.0.0.1:PORT (any free port for 0)."""
    ready: dict[str, int] = {}
    started = threading.Event()

    async def run() -> None:
        async with serve(_hear, "127.0.0.1", port) as server:
            ready["port"] = server.sockets[0].getsockname()[1]
            started.set()
            await server.serve_forever()

    threading.Thread(target=lambda: asyncio.run(run()), daemon=True).start()
    started.wait(5)
    return f"ws://127.0.0.1:{ready['port']}"
