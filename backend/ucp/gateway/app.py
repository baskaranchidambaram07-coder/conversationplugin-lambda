"""Conversation gateway: the public runtime API (M4)."""

import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager

import httpx2
from fastapi import FastAPI, Request
from sqlalchemy import text

from ucp import database
from ucp.blobs import Blobs
from ucp.gateway import api, pipeline, public, voice
from ucp.gateway.pipeline import Problem
from ucp.identity import ProviderKeys
from ucp.pf import PfConnector, PfProfile
from ucp.sessions import Keys, Limiter
from ucp.settings import Settings
from ucp.speech import speech_service
from ucp.store import Store
from ucp.turns import Turns
from ucp.vault import Sealed, Vault
from ucp.widgets import Widgets


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    if settings.speech not in ("none", "fake", "aws"):
        raise ValueError(f"UCP_SPEECH must be none, fake or aws, not {settings.speech!r}")
    pipeline.install_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            if settings.database_url:
                # A steady pool: a connection opened under a burst and closed after costs PostgreSQL a new process.
                engine = database.engine(
                    settings.database_url, pool_size=30, max_overflow=20, pool_pre_ping=True, pool_recycle=1800
                )
                stack.push_async_callback(engine.dispose)
                app.state.store = Store(engine)
                app.state.limiter = Limiter(app.state.store)
                app.state.widgets = Widgets(app.state.store)
                app.state.turns = Turns(app.state.store)
                if settings.secrets_key:  # secrets set through the admin API (M8), opened only here
                    app.state.sealed = Sealed(app.state.store, Vault(settings.secrets_key))
            # One client for every PF call. PF stays quiet for seconds before the first word, so reads wait 60 s.
            client = await stack.enter_async_context(
                httpx2.AsyncClient(timeout=httpx2.Timeout(10, read=60), limits=httpx2.Limits(max_connections=500))
            )
            profiles = json.loads(settings.agent_profiles or "{}")
            app.state.connectors = {name: PfConnector(PfProfile(**value), client) for name, value in profiles.items()}
            app.state.provider_keys = ProviderKeys(client)
            app.state.client = client
            app.state.listener, app.state.speaker = speech_service(
                settings.speech, settings.region, client, settings.listen_endpoint
            )
            if settings.files_bucket:
                app.state.blobs = Blobs(settings.files_bucket, settings.region, client, settings.files_endpoint)
            # Where the chat's browser goes besides here, for its page's content policy (ucp.gateway.public).
            app.state.reached = [
                origin for origin in (app.state.blobs and app.state.blobs.origin, app.state.listener.origin) if origin
            ]
            yield
            # Answers still being written finish and are stored before the connections they need close.
            running = getattr(app.state, "turns", None) and app.state.turns.tasks
            if running:
                await asyncio.wait(running, timeout=100)

    # The API description is exported to protocol/openapi.json (ucp.gateway.openapi), never served: the gateway is
    # public and describes nothing about itself.
    app = FastAPI(
        title="Conversation Gateway",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    pipeline.install(app)
    app.state.keys = Keys(settings.session_keys) if settings.session_keys else None
    app.state.limiter = None  # counts in the database, so there is none without one
    app.state.blobs = None  # attached files' bucket; without one, attachments are refused
    app.state.reached = []
    app.state.sealed = None
    app.state.tenant_connectors = {}
    app.state.host_secrets = {
        name: Keys(value).keys for name, value in json.loads(settings.host_secrets or "{}").items()
    }
    app.state.signed_in_seconds = settings.signed_in_seconds
    app.state.public_origin = settings.public_origin
    app.state.visitor_address_header = settings.visitor_address_header
    app.include_router(public.router)
    app.include_router(api.router)
    app.include_router(voice.router)
    if settings.web_dir:
        app.include_router(public.files(settings.web_dir, settings.test_page_widget))

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """The process is up. The load balancer restarts a task that stops answering."""
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> dict[str, str]:
        """The gateway can serve: its database answers."""
        store: Store | None = getattr(request.app.state, "store", None)
        if not store:
            raise Problem("assistant_unavailable", retryable=True)
        try:
            async with store.engine.connect() as db:
                await db.execute(text("select 1"))
        except Exception as error:
            raise Problem("assistant_unavailable", retryable=True) from error
        return {"status": "ok"}

    return app


app = create_app()
