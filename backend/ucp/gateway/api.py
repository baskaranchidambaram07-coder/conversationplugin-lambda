"""The chat's API (M4-T4 to M4-T6). Only our own chat page calls it: a request another site's page makes is
refused, and no cross-origin headers are ever sent, so a browser shows other sites nothing."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ucp import files, protocol
from ucp.aws import NoCredentials
from ucp.blobs import Blobs, BlobsUnavailable
from ucp.connector import AgentFile
from ucp.gateway.pipeline import Problem
from ucp.gateway.public import widgets_of
from ucp.identity import Identity, expiry, verify_provider_token, verify_shared_secret
from ucp.pf import PfConnector, PfProfile
from ucp.sessions import ANONYMOUS_SECONDS, Keys, Limiter, Session, anonymous_user
from ucp.store import Owner, Store, TurnInProgress, UnknownAttachment, new_id
from ucp.turns import Turns
from ucp.widgets import Widget

log = logging.getLogger("ucp.gateway")
REFUSALS_PER_MINUTE = 10  # host tokens refused from one address before it must wait
FEEDBACK_PER_MINUTE = 30  # ratings from one visitor
CHANGES_PER_MINUTE = 30  # projects started or renamed, and answers pinned, by one visitor
UPLOADS_PER_MINUTE = 20  # files attached by one visitor
UPLOAD_SECONDS = 300  # how long a browser has to send a file's bytes to the address it was given
SCAN_WAIT = 20  # seconds one request waits for the scan's verdict before the chat is asked to come back
FILE_TYPES = {kind: {} for kind in dict.fromkeys(files.TYPES.values())}  # for the API description, in a fixed order


def same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    ours = request.app.state.public_origin or f"{request.url.scheme}://{request.url.netloc}"
    if origin is not None and origin != ours:
        raise Problem("forbidden")


def visitor_address(request: Request) -> str:
    """The visitor's address, for the limits per address. Behind the content delivery network every request comes
    from the load balancer, so the address the network saw is taken from its header ("address:port")."""
    header = request.app.state.visitor_address_header
    if header and (seen := request.headers.get(header)):
        return seen.rsplit(":", 1)[0]
    return request.client.host if request.client else "unknown"


router = APIRouter(prefix="/v1", dependencies=[Depends(same_origin)], responses={"4XX": {"model": protocol.ApiError}})


def _keys(request: Request) -> Keys:
    keys: Keys | None = getattr(request.app.state, "keys", None)
    if not keys:
        raise Problem("assistant_unavailable", retryable=True)
    return keys


async def visitor(request: Request) -> Session:
    """The caller's session, from `Authorization: Bearer`. Anything else is an ended session."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Problem("session_expired")
    return _keys(request).verify(token)


def owner(session: Session) -> Owner:
    return Owner(session.tenant_id, session.widget_id, session.user_id)


async def _sealed(request: Request, tenant_id: str, kind: str, name: str) -> str | None:
    """A secret the tenant set through the admin API (M8), looked for before the platform's own settings."""
    sealed = request.app.state.sealed
    try:
        return await sealed.get(tenant_id, kind, name) if sealed else None
    except ValueError:
        log.error("tenant %s's %s %s cannot be opened with the keys held", tenant_id, kind, name)
        return None


async def _shared_secret(request: Request, widget: Widget, identity: Identity, token: str) -> str:
    widget_id = widget.widget_id
    sealed = await _sealed(request, widget.document.tenant_id, "host", identity.secret)
    secret = Keys(sealed).keys if sealed else request.app.state.host_secrets.get(identity.secret)
    if not secret:
        log.error("widget %s names host secret %s, which is not configured", widget_id, identity.secret)
        raise Problem("assistant_unavailable", retryable=True)
    subject, token_hash, expires = verify_shared_secret(token, identity, widget_id, secret)
    if not await _store(request).use_host_token(widget_id, token_hash, expiry(expires)):
        log.info("host token refused: used before")
        raise Problem("forbidden")
    return subject


@router.post("/sessions", summary="Start a session for a visitor of a widget")
async def start_session(body: protocol.SessionRequest, request: Request) -> protocol.Session:
    limiter: Limiter = request.app.state.limiter
    widget = await widgets_of(request).get(body.widget_id)
    if not widget:
        raise Problem("not_found")
    address = visitor_address(request)
    # Counted per widget, as each widget sets its own limit.
    await limiter.check(
        f"sessions:{widget.widget_id}:{address}", widget.document.limits.sessions_per_minute_per_address
    )
    document, keys = widget.document, _keys(request)
    if body.host_token is None:
        if document.sign_in == "signed_in":
            raise Problem("forbidden")  # this widget is for signed-in visitors only
        session = Session(anonymous_user(), document.tenant_id, widget.widget_id, widget.version, "anonymous")
        return protocol.Session(token=keys.issue(session), expires_in=ANONYMOUS_SECONDS)
    if document.sign_in == "anonymous" or not document.identity:
        raise Problem("forbidden")  # a token sent to a widget that takes none is a mistake on the host's side
    identity = document.identity
    try:
        if identity.secret:
            subject = await _shared_secret(request, widget, identity, body.host_token)
        else:
            subject = await verify_provider_token(
                body.host_token, identity, widget.widget_id, request.app.state.provider_keys
            )
    except Problem as refused:
        if refused.code == "forbidden":  # repeated failures from one address are slowed down
            await limiter.check(f"refused-host-tokens:{address}", REFUSALS_PER_MINUTE)
        raise
    user = await _store(request).user_for(document.tenant_id, identity.provider, subject)
    seconds = request.app.state.signed_in_seconds
    session = Session(user, document.tenant_id, widget.widget_id, widget.version, "signed_in")
    return protocol.Session(token=keys.issue(session, seconds=seconds), expires_in=seconds)


# Conversations and messages (M4-T5, M4-T6)


def _store(request: Request) -> Store:
    store: Store | None = getattr(request.app.state, "store", None)
    if not store:
        raise Problem("assistant_unavailable", retryable=True)
    return store


async def _connector(request: Request, tenant_id: str, name: str) -> PfConnector | None:
    """The tenant's own connection profile of that name, set through the admin API, or else the platform's. One
    connector per profile while it stays the same, so its PF sign-in is reused."""
    sealed = await _sealed(request, tenant_id, "profile", name)
    if not sealed:
        return request.app.state.connectors.get(name)
    held = request.app.state.tenant_connectors
    key = (tenant_id, name)
    if key not in held or held[key][0] != sealed:
        held[key] = (sealed, PfConnector(PfProfile(**json.loads(sealed)), request.app.state.client))
    return held[key][1]


async def _widget(request: Request, session: Session) -> Widget:
    """The session's widget, as published now. A widget withdrawn, or moved to another tenant, ends the session."""
    widget = await widgets_of(request).get(session.widget_id)
    if not widget or widget.document.tenant_id != session.tenant_id:
        raise Problem("session_expired")
    return widget


def _cursor(conversation: protocol.Conversation) -> str:
    """Where a conversation list stopped: its last entry's time and ID, in nothing a URL would change."""
    return f"{conversation.updated_at.astimezone(UTC).isoformat().replace('+00:00', 'Z')}_{conversation.id}"


def _after(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    moment, _, last = cursor.partition("_")
    try:
        at = datetime.fromisoformat(moment)
    except ValueError as error:
        raise Problem("invalid_request") from error
    if at.tzinfo is None or not last:
        raise Problem("invalid_request")
    return at, last


type Visitor = Annotated[Session, Depends(visitor)]
type Limit = Annotated[int, Query(ge=1, le=50)]


def signed_in(session: Session) -> Session:
    """Projects and pins belong to a signed-in visitor; an anonymous one has nothing to come back to."""
    if session.mode != "signed_in":
        raise Problem("forbidden")
    return session


@router.post("/conversations", status_code=201, summary="Start a conversation, inside a project if one is named")
async def create_conversation(
    request: Request, session: Visitor, body: protocol.Filing | None = None
) -> protocol.Conversation:
    await _widget(request, session)
    project_id = body.project_id if body else None
    if project_id:
        signed_in(session)
    conversation = await _store(request).create_conversation(owner(session), project_id)
    if not conversation:
        raise Problem("not_found")
    return conversation


@router.patch("/conversations/{conversation_id}", summary="File a conversation under a project, or under none")
async def file_conversation(
    conversation_id: protocol.Id, body: protocol.Filing, request: Request, session: Visitor
) -> protocol.Conversation:
    signed_in(session)
    conversation = await _store(request).file_conversation(owner(session), conversation_id, body.project_id)
    if not conversation:
        raise Problem("not_found")
    return conversation


@router.get("/conversations", summary="The visitor's conversations, most recently active first")
async def list_conversations(
    request: Request,
    session: Visitor,
    before: protocol.Cursor | None = None,
    limit: Limit = 20,
    project: protocol.Id | None = None,
) -> protocol.ConversationPage:
    found = await _store(request).conversations(owner(session), _after(before), limit + 1, project)
    more = len(found) > limit
    return protocol.ConversationPage(conversations=found[:limit], next=_cursor(found[limit - 1]) if more else None)


@router.get("/conversations/{conversation_id}/messages", summary="A page of a conversation, oldest first")
async def read_messages(
    conversation_id: protocol.Id,
    request: Request,
    session: Visitor,
    before: Annotated[str | None, Query(pattern=r"^[0-9]{1,9}$")] = None,
    limit: Limit = 20,
) -> protocol.MessagePage:
    store = _store(request)
    if not await store.conversation(owner(session), conversation_id):
        raise Problem("not_found")
    found, older = await store.messages(owner(session), conversation_id, int(before) if before else None, limit)
    return protocol.MessagePage(messages=found, next=str(older) if older is not None else None)


@router.get("/conversations/{conversation_id}/messages/{message_id}", summary="One message, as stored now")
async def read_message(
    conversation_id: protocol.Id, message_id: protocol.Id, request: Request, session: Visitor
) -> protocol.Message:
    message = await _store(request).message(owner(session), conversation_id, message_id)
    if not message:
        raise Problem("not_found")
    return message


# Projects (signed-in visitors)


@router.get("/projects", summary="The visitor's projects, most recently active first")
async def list_projects(request: Request, session: Visitor) -> protocol.ProjectPage:
    return protocol.ProjectPage(projects=await _store(request).projects(owner(signed_in(session))))


@router.post("/projects", status_code=201, summary="Start a project")
async def create_project(body: protocol.ProjectName, request: Request, session: Visitor) -> protocol.Project:
    await request.app.state.limiter.check(f"projects:{signed_in(session).user_id}", CHANGES_PER_MINUTE)
    return await _store(request).create_project(owner(session), body.name.strip())


@router.patch("/projects/{project_id}", summary="Rename a project")
async def rename_project(
    project_id: protocol.Id, body: protocol.ProjectName, request: Request, session: Visitor
) -> protocol.Project:
    await request.app.state.limiter.check(f"projects:{signed_in(session).user_id}", CHANGES_PER_MINUTE)
    project = await _store(request).rename_project(owner(session), project_id, body.name.strip())
    if not project:
        raise Problem("not_found")
    return project


@router.delete("/projects/{project_id}", status_code=204, summary="Delete a project; its conversations stay, unfiled")
async def delete_project(project_id: protocol.Id, request: Request, session: Visitor) -> Response:
    if not await _store(request).delete_project(owner(signed_in(session)), project_id):
        raise Problem("not_found")
    return Response(status_code=204)


# Attachments (M10)


def _blobs(request: Request) -> Blobs:
    blobs: Blobs | None = request.app.state.blobs
    if not blobs:  # no bucket set: nothing can be scanned, so nothing is taken
        raise Problem("assistant_unavailable", retryable=True, retry_after=30)
    return blobs


def _kept(conversation_id: str, file_id: str) -> str:
    return f"files/{conversation_id}/{file_id}"


@router.post(
    "/conversations/{conversation_id}/uploads",
    status_code=201,
    summary="Ask to attach a file (doc, docx, pdf, jpg, jpeg or png, at most 10 MB); the reply says where its bytes go",
)
async def start_upload(
    conversation_id: protocol.Id, body: protocol.UploadRequest, request: Request, session: Visitor
) -> protocol.Upload:
    widget = await _widget(request, session)
    if not widget.config.attachments_enabled:
        raise Problem("forbidden")
    await request.app.state.limiter.check(f"files:{session.user_id}", UPLOADS_PER_MINUTE)
    try:
        files.named(body.name, body.size)
    except ValueError as error:
        raise Problem("invalid_request") from error
    if not await _store(request).conversation(owner(session), conversation_id):
        raise Problem("not_found")
    file_id = new_id("f")
    try:
        url = await _blobs(request).upload_address(f"incoming/{conversation_id}/{file_id}", body.size, UPLOAD_SECONDS)
    except NoCredentials as error:
        log.error("no address to upload to: %s", error)
        raise Problem("assistant_unavailable", retryable=True, retry_after=30) from error
    return protocol.Upload(id=file_id, url=url, expires_in=UPLOAD_SECONDS)


async def _verdict(blobs: Blobs, key: str) -> str | None:
    """The scan's verdict on an uploaded file (or that no such file waits), waited for up to SCAN_WAIT seconds;
    None if it has none by then."""
    for _ in range(SCAN_WAIT):
        if found := await blobs.verdict(key):
            return found
        await asyncio.sleep(1)
    return None


@router.post(
    "/conversations/{conversation_id}/files",
    status_code=201,
    summary="Keep an uploaded file once its bytes match its name and the scan has passed it; send its ID with the "
    "question. Safe to ask again while the scan has no verdict.",
)
async def keep_file(
    conversation_id: protocol.Id, body: protocol.FileRequest, request: Request, session: Visitor
) -> protocol.FileBlock:
    widget = await _widget(request, session)
    if not widget.config.attachments_enabled:
        raise Problem("forbidden")
    mine, store, blobs = owner(session), _store(request), _blobs(request)
    if kept := await store.file(mine, conversation_id, body.upload):
        return kept  # asked again after it was kept
    if not await store.conversation(mine, conversation_id):
        raise Problem("not_found")
    incoming, kept_at = f"incoming/{conversation_id}/{body.upload}", _kept(conversation_id, body.upload)
    try:
        # The verdict first: the bucket lets nothing but the scan read a file the scan has not passed.
        verdict = await _verdict(blobs, incoming)
        if verdict is None:  # fails closed: a file nothing has scanned yet is not kept
            raise Problem("assistant_unavailable", retryable=True, retry_after=3)
        if verdict in ("unsafe", "failed"):
            await blobs.delete(incoming)
            log.warning("an upload to widget %s was refused: the scan said %s", session.widget_id, verdict)
            raise Problem("unsafe_file" if verdict == "unsafe" else "assistant_unavailable")
        # Not waiting there: nothing was uploaded under this ID, or an earlier try kept it and then could not
        # record it. That one is scanned already, so only the record is missing.
        at = incoming if verdict == "clean" else kept_at
        data = await blobs.get(at)
        if data is None:
            raise Problem("invalid_request")
        try:
            clean, kind = files.checked(body.name, data)
        except ValueError as error:
            await blobs.delete(at)
            raise Problem("invalid_request") from error
        if at == incoming:
            await blobs.keep(incoming, kept_at)
    except (BlobsUnavailable, NoCredentials) as error:
        log.error("an upload to widget %s could not be checked: %s", session.widget_id, error)
        raise Problem("assistant_unavailable", retryable=True, retry_after=30) from error
    block = protocol.FileBlock(type="file", id=body.upload, name=clean, size=len(data), content_type=kind)
    await store.add_file(mine, conversation_id, block)
    return block


@router.get(
    "/conversations/{conversation_id}/files/{file_id}",
    responses={200: {"content": FILE_TYPES}},
    summary="A file attached to a question, always as a download",
)
async def download(conversation_id: protocol.Id, file_id: protocol.Id, request: Request, session: Visitor) -> Response:
    found = await _store(request).file(owner(session), conversation_id, file_id)
    if not found:
        raise Problem("not_found")
    try:
        data = await _blobs(request).get(_kept(conversation_id, file_id))
    except (BlobsUnavailable, NoCredentials) as error:
        log.error("a file of widget %s could not be read: %s", session.widget_id, error)
        raise Problem("assistant_unavailable", retryable=True) from error
    if data is None:
        raise Problem("not_found")
    # Saved, never shown: the browser offers it as a download, and the pipeline's policy lets nothing in it run.
    headers = {
        "content-disposition": f"attachment; filename*=UTF-8''{quote(found.name, safe='')}",
        "cross-origin-resource-policy": "same-origin",
    }
    return Response(data, media_type=found.content_type, headers=headers)


async def _attached(request: Request, conversation_id: str, file_ids: list[str]) -> list[AgentFile]:
    """The files sent with a question, with their bytes, for the agent. UnknownAttachment if one is not in the
    conversation."""
    blobs = _blobs(request)
    sent = await _store(request).files_sent(conversation_id, file_ids)
    read = await asyncio.gather(*(blobs.get(_kept(conversation_id, file.id)) for file in sent))
    if None in read:
        raise UnknownAttachment
    return [AgentFile(file.name, file.content_type, data) for file, data in zip(sent, read, strict=True)]


# Pinned answers (signed-in visitors)


@router.get("/pins", summary="The visitor's pinned answers, the newest pin first")
async def list_pins(request: Request, session: Visitor) -> protocol.PinPage:
    return protocol.PinPage(pins=await _store(request).pinned(owner(signed_in(session))))


@router.put(
    "/conversations/{conversation_id}/messages/{message_id}/pin", status_code=204, summary="Pin a finished answer"
)
async def pin(conversation_id: protocol.Id, message_id: protocol.Id, request: Request, session: Visitor) -> Response:
    await request.app.state.limiter.check(f"pins:{signed_in(session).user_id}", CHANGES_PER_MINUTE)
    if not await _store(request).pin(owner(session), conversation_id, message_id):
        raise Problem("not_found")
    return Response(status_code=204)


@router.delete("/conversations/{conversation_id}/messages/{message_id}/pin", status_code=204, summary="Unpin an answer")
async def unpin(conversation_id: protocol.Id, message_id: protocol.Id, request: Request, session: Visitor) -> Response:
    await _store(request).unpin(owner(signed_in(session)), conversation_id, message_id)
    return Response(status_code=204)


@router.put(
    "/conversations/{conversation_id}/messages/{message_id}/feedback",
    status_code=204,
    summary="Rate a finished answer, like or dislike, with an optional comment; a second rating replaces the first",
)
async def rate(
    conversation_id: protocol.Id, message_id: protocol.Id, body: protocol.Feedback, request: Request, session: Visitor
) -> Response:
    await request.app.state.limiter.check(f"feedback:{session.user_id}", FEEDBACK_PER_MINUTE)
    comment = (body.comment or "").strip() or None
    if not await _store(request).rate(owner(session), session.mode, conversation_id, message_id, body.rating, comment):
        raise Problem("not_found")
    return Response(status_code=204)


@router.delete(
    "/conversations/{conversation_id}/messages/{message_id}/feedback",
    status_code=204,
    summary="Take back a rating",
)
async def unrate(conversation_id: protocol.Id, message_id: protocol.Id, request: Request, session: Visitor) -> Response:
    await _store(request).unrate(owner(session), conversation_id, message_id)
    return Response(status_code=204)


@router.post(
    "/conversations/{conversation_id}/messages",
    summary="Ask a question. The answer streams as StreamEvent lines, or arrives whole as a Message for "
    "`Accept: application/json`.",
    responses={200: {"content": {"text/event-stream": {}}, "model": protocol.Message}},
)
async def send_message(
    conversation_id: protocol.Id, body: protocol.SendMessage, request: Request, session: Visitor
) -> Response:
    widget = await _widget(request, session)
    if body.attachments and not widget.config.attachments_enabled:
        raise Problem("forbidden")
    limits, profile = widget.document.limits, widget.document.agent_profile
    await request.app.state.limiter.check(f"messages:{session.user_id}", limits.messages_per_minute_per_session)
    connector = await _connector(request, widget.document.tenant_id, profile)
    if not connector:
        log.error("widget %s names agent profile %s, which is not configured", widget.widget_id, profile)
        raise Problem("assistant_unavailable", retryable=True)
    turns: Turns = request.app.state.turns
    await turns.admit(widget.document.tenant_id, profile, limits.concurrent_turns)
    mine, store = owner(session), _store(request)
    try:
        # Read before anything is stored, so a bucket that cannot be reached leaves no half-started turn behind.
        attached = await _attached(request, conversation_id, body.attachments) if body.attachments else ()
        asked = (body.client_message_id, body.text, widget.version, connector.version, body.attachments)
        turn = await store.start_turn(mine, conversation_id, *asked)
    except TurnInProgress as error:
        raise Problem("turn_in_progress", retryable=True, retry_after=5) from error
    except UnknownAttachment as error:
        raise Problem("invalid_request") from error
    except (BlobsUnavailable, NoCredentials) as error:
        log.error("the files of a question to widget %s could not be read: %s", widget.widget_id, error)
        raise Problem("assistant_unavailable", retryable=True) from error
    if not turn:
        raise Problem("not_found")

    accept = request.headers.get("accept", "")
    whole = "application/json" in accept and "text/event-stream" not in accept
    if turn.repeat:
        if whole:
            return JSONResponse((await turns.settled(mine, turn)).model_dump(mode="json"))
        stream = turns.replay(mine, turn)
    else:
        received = getattr(request.state, "received", None)
        # Read aloud only in a language the widget offers; otherwise the answer is text alone, as it always is.
        voiced = widget.config.voice_enabled and body.speak in widget.config.voice_languages
        speak = (request.app.state.speaker, body.speak) if voiced else None
        queue, task, timing = turns.start(
            turn, widget.document.tenant_id, profile, connector, body.text, received, attached, speak
        )
        if whole:
            await asyncio.shield(task)  # a caller who leaves does not cancel the answer
            return JSONResponse((await turns.settled(mine, turn)).model_dump(mode="json"))
        stream = turns.watch(queue, timing)
    # No buffering on the way, so each piece reaches the visitor as it is written.
    headers = {"cache-control": "no-store", "x-accel-buffering": "no"}
    return StreamingResponse(stream, media_type="text/event-stream", headers=headers)
