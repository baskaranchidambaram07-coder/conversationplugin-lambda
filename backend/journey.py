"""The API journey (M4 end-to-end): one visitor's path through a running gateway, checking every reply against the
message format. It runs against any gateway, local or deployed, so it is also the smoke test after a deployment.

    cd backend && uv run python journey.py http://localhost:8200 w_gateway

Prints each step; exits non-zero, naming the step, at the first thing wrong. It asks one question, so against a
real agent it costs one answer.
"""

import hashlib
import secrets
import sys
import time

import httpx2

from ucp.protocol import ADAPTERS, ApiError, Conversation, ConversationPage, Message, MessagePage, Session, WidgetConfig

EVENTS = ADAPTERS["StreamEvent"]


def step(name: str, ok: bool) -> None:
    print(f"{'ok' if ok else 'FAILED'}  {name}")
    if not ok:
        sys.exit(1)


def hashed(request: httpx2.Request) -> None:
    """Names a body's SHA-256, as CloudFront needs to sign a request on its way to a function (docs/lambda-plan.md,
    L2). The chat and the console do the same."""
    if body := request.read():
        request.headers["x-amz-content-sha256"] = hashlib.sha256(body).hexdigest()


def client(base_url: str, read: float = 120) -> httpx2.Client:
    hooks = {"request": [hashed]}
    return httpx2.Client(base_url=base_url, timeout=httpx2.Timeout(10, read=read), event_hooks=hooks)


def attach(http: httpx2.Client, auth: dict, conversation_id: str, name: str, data: bytes, wait: float = 300):
    """Attaches a file as the chat does: asks where to send it, sends it there, and has it kept, coming back for as
    long as the scan has no verdict. Returns the last reply."""
    at = f"/v1/conversations/{conversation_id}"
    asked = http.post(f"{at}/uploads", json={"name": name, "size": len(data)}, headers=auth)
    if asked.status_code != 201:
        return asked
    httpx2.put(asked.json()["url"], content=data, timeout=60).raise_for_status()
    deadline = time.monotonic() + wait
    while True:
        kept = http.post(f"{at}/files", json={"upload": asked.json()["id"], "name": name}, headers=auth)
        if kept.status_code != 503 or not kept.json().get("retryable") or time.monotonic() > deadline:
            return kept
        time.sleep(kept.json().get("retry_after") or 3)


def ask(http: httpx2.Client, path: str, key: str, auth: dict) -> list:
    body = {"text": "Hello from the API journey", "client_message_id": key}
    with http.stream("POST", path, json=body, headers={**auth, "accept": "text/event-stream"}) as reply:
        reply.raise_for_status()
        return [EVENTS.validate_json(line[6:]) for line in reply.iter_lines() if line.startswith("data: ")]


def main(base_url: str, widget_id: str) -> None:
    with client(base_url) as http:
        config = WidgetConfig.model_validate_json(http.get(f"/v1/widgets/{widget_id}/config").content)
        step("the widget's public settings are in the message format", config.widget_id == widget_id)

        reply = http.post("/v1/sessions", json={"widget_id": widget_id, "host_token": None})
        auth = {"authorization": f"Bearer {Session.model_validate_json(reply.content).token}"}
        step("an anonymous session starts", reply.status_code == 200)

        refused = http.get("/v1/conversations")
        step("without the session, nothing", ApiError.model_validate_json(refused.content).code == "session_expired")

        conversation = Conversation.model_validate_json(http.post("/v1/conversations", headers=auth).content)
        step("a conversation starts", conversation.title is None)

        path = f"/v1/conversations/{conversation.id}/messages"
        key = f"journey_{secrets.token_hex(4)}"
        events = ask(http, path, key, auth)
        kinds = [event.type for event in events]
        step(
            "the answer streams from started to completed",
            kinds[0] == "message.started" and kinds[-1] == "message.completed",
        )
        step("its events are numbered in order", [event.seq for event in events] == list(range(len(events))))
        answer = next(event.block.text for event in events if event.type == "content_block.completed")

        stored = Message.model_validate_json(http.get(f"{path}/{events[0].message_id}", headers=auth).content)
        step("the answer is stored as it was streamed", stored.status == "complete" and stored.blocks[0].text == answer)

        again = ask(http, path, key, auth)
        step("the same question again returns the same answer", again[0].message_id == events[0].message_id)

        page = MessagePage.model_validate_json(http.get(path, headers=auth).content)
        step(
            "the conversation reads back, question then answer",
            [m.role for m in page.messages] == ["user", "assistant"],
        )

        listed = ConversationPage.model_validate_json(http.get("/v1/conversations", headers=auth).content)
        step("the conversation is in the visitor's list", conversation.id in [c.id for c in listed.conversations])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python journey.py <gateway URL> <widget ID>")
    main(*sys.argv[1:])
