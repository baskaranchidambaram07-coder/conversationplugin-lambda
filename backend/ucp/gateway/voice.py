"""Voice (M11): the visitor's consent, and the link that lets their browser speak to the speech service (docs/voice.md;
docs/lambda-plan.md, 3.2). The gateway hears nothing itself: it checks who may speak, signs an address good for one
utterance, and the audio goes from the browser to the speech service. No audio is kept anywhere, and what was heard
reaches us only as the question the visitor then sends."""

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ucp import protocol
from ucp.aws_speech import LINK_SECONDS
from ucp.gateway.api import Visitor, _store, _widget, owner, same_origin
from ucp.gateway.pipeline import Problem, correlation
from ucp.speech import SpeechUnavailable

log = logging.getLogger("ucp.voice")
CONSENTS_PER_MINUTE = 10
LISTENER_SECONDS = 10  # how long one link counts as a listener of its tenant: about one question's length

router = APIRouter(prefix="/v1", dependencies=[Depends(same_origin)], responses={"4XX": {"model": protocol.ApiError}})


@router.post("/voice/consent", status_code=204, summary="Record that the visitor accepted the voice notice")
async def consent(body: protocol.VoiceConsent, request: Request, session: Visitor) -> Response:
    widget = await _widget(request, session)
    if not widget.config.voice_enabled:
        raise Problem("forbidden")
    await request.app.state.limiter.check(f"voice-consent:{session.user_id}", CONSENTS_PER_MINUTE)
    await _store(request).consent_to_voice(owner(session), session.mode, body.version, body.engine)
    return Response(status_code=204)


@router.post(
    "/voice/listen",
    summary="A WebSocket address at the speech service, good for one utterance: the browser sends its audio there",
)
async def listen(body: protocol.ListenRequest, request: Request, session: Visitor) -> protocol.ListenLink:
    widget = await _widget(request, session)
    if not widget.config.voice_enabled or body.language not in widget.config.voice_languages:
        raise Problem("forbidden")
    limits, limiter = widget.document.limits, request.app.state.limiter
    await limiter.check(f"utterances:{session.user_id}", limits.utterances_per_minute_per_session)
    if not await _store(request).consented_to_voice(owner(session), "service"):
        raise Problem("forbidden")
    # No socket of ours to count, so a tenant's listeners at once are its links in the last ten seconds.
    await limiter.check(f"listeners:{widget.document.tenant_id}", limits.concurrent_listeners, LISTENER_SECONDS)
    try:
        url = await request.app.state.listener.link(body.language)
    except SpeechUnavailable as error:
        log.warning("voice: no link to the speech service (%s), reference %s", error, correlation.get())
        raise Problem("assistant_unavailable", retryable=True) from error
    return protocol.ListenLink(url=url, expires_in=LINK_SECONDS)
