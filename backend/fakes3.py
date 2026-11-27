"""A stand-in for the bucket attached files are kept in, for development and the gateway's tests: the few calls of S3
the gateway and the chat make (put, get, copy, delete, and the tags of an object), and GuardDuty Malware Protection's
verdict as the tag it writes. Like the real scan it finds the EICAR test file (anti-virus software's harmless agreed
test signature) anywhere in an object, and nothing else. Signatures are not checked: AWS's own are (ucp.aws's tests).

The EICAR string is kept in base64 so no file in this repository holds it: anti-virus software on a developer's
machine would quarantine the file.
"""

import base64
import io
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

EICAR = base64.b64decode("WDVPIVAlQEFQWzRcUFpYNTQoUF4pN0NDKTd9JEVJQ0FSLVNUQU5EQVJELUFOVElWSVJVUy1URVNULUZJTEUhJEgrSCo=")
TAG = "GuardDutyMalwareScanStatus"

PACKAGE = "http://schemas.openxmlformats.org/package/2006"
WORD_PARTS = {
    "[Content_Types].xml": f'<Types xmlns="{PACKAGE}/content-types"><Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
    'ContentType="application/xml"/><Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
    "_rels/.rels": f'<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/></Relationships>',
}


def word_document(text: str, extra: dict[str, bytes] | None = None) -> bytes:
    """A one-paragraph Word document holding `text`, made by hand so tests need no library. `extra` adds parts,
    stored uncompressed."""
    body = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    body += f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:  # stored, so this stand-in sees an extra part's bytes too
        for name, part in {**WORD_PARTS, "word/document.xml": body, **(extra or {})}.items():
            archive.writestr(name, part)
    return buffer.getvalue()


def infected_word_document() -> bytes:
    """A Word document carrying the EICAR file inside it: it passes the type checks (ucp.files), and the scan finds
    the test signature when it unpacks it, as it would a real virus hidden in an Office file."""
    return word_document("A harmless test of the virus scan.", {"word/media/eicar.com": EICAR})


class Bucket:
    """What the stand-in holds, for a test to look at and to steer: `delay` is how long the scan takes, and
    `verdicts` gives an object's tag a value of the test's choosing (None: never tagged)."""

    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.objects: dict[str, tuple[bytes, float]] = {}  # by /bucket/key: the bytes and when they arrived
        self.delay = 0.0
        self.verdicts: dict[str, str | None] = {}

    def tag(self, path: str) -> str | None:
        data, arrived = self.objects[path]
        if path in self.verdicts:
            return self.verdicts[path]
        if time.monotonic() - arrived < self.delay:
            return None
        return "THREATS_FOUND" if EICAR in data else "NO_THREATS_FOUND"


def start(port: int = 0) -> Bucket:
    """Runs the stand-in on its own thread, on any free port for 0."""

    class Answer(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):  # quiet: the tests' output is the tests'
            pass

        def reply(self, status: int, body: bytes = b"", kind: str = "application/xml") -> None:
            self.send_response(status)
            # A browser uploads from the chat's page, another origin: the real bucket's CORS rule allows it too.
            self.send_header("access-control-allow-origin", "*")
            self.send_header("access-control-allow-methods", "PUT")
            self.send_header("access-control-allow-headers", "content-type")
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self.reply(204)

        def do_PUT(self) -> None:
            path = urlsplit(self.path).path
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            if source := self.headers.get("x-amz-copy-source"):
                if source not in bucket.objects:
                    return self.reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                body = bucket.objects[source][0]
            bucket.objects[path] = (body, time.monotonic())
            self.reply(200)

        def do_GET(self) -> None:
            address = urlsplit(self.path)
            if address.path not in bucket.objects:
                return self.reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
            if address.query == "tagging":
                found = bucket.tag(address.path)
                tag = f"<Tag><Key>{TAG}</Key><Value>{found}</Value></Tag>" if found else ""
                return self.reply(200, f"<Tagging><TagSet>{tag}</TagSet></Tagging>".encode())
            self.reply(200, bucket.objects[address.path][0], "application/octet-stream")

        def do_DELETE(self) -> None:
            bucket.objects.pop(urlsplit(self.path).path, None)
            self.reply(204)

    server = ThreadingHTTPServer(("127.0.0.1", port), Answer)
    bucket = Bucket(f"http://127.0.0.1:{server.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return bucket
