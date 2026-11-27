"""Message format, version 1: the one definition of everything the gateway and the browser exchange (D8).

Generated from these models, never edited by hand:
    cd backend && uv run python -m ucp.protocol           writes protocol/schema/v1.json
    npm run generate --workspace @ucp/protocol            writes protocol/src/v1.ts from that schema
"""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Discriminator, Field, Tag, TypeAdapter
from pydantic.json_schema import GenerateJsonSchema

SCHEMA_FILE = Path(__file__).resolve().parents[2] / "protocol" / "schema" / "v1.json"

type Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="Our opaque ID. Never a PF ID.")]
type Index = Annotated[int, Field(ge=0)]


class _Model(BaseModel):
    # Strict and closed: nothing is coerced, and a field not listed here cannot reach the browser (D15).
    model_config = ConfigDict(strict=True, extra="forbid")


# Content blocks


class TextBlock(_Model):
    """Plain text, shown exactly as written and never interpreted. Used for what the user typed."""

    type: Literal["text"]
    text: str


class MarkdownBlock(_Model):
    """Markdown. Tables, code and fenced diagram blocks travel inside it (D9)."""

    type: Literal["markdown"]
    text: str


class FileBlock(_Model):
    """A file the visitor attached to a question (M10), downloaded from
    GET /v1/conversations/{id}/files/{file id}. Also the reply when an uploaded file is kept."""

    type: Literal["file"]
    id: Id
    name: Annotated[str, Field(min_length=1, max_length=200)]
    size: Annotated[int, Field(ge=1)] = Field(description="Bytes.")
    content_type: Literal[
        "application/pdf",
        "image/png",
        "image/jpeg",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ]


class UploadRequest(_Model):
    """Body of POST /v1/conversations/{id}/uploads: a file the visitor wants to attach (M10): doc, docx, pdf, jpg,
    jpeg or png."""

    name: Annotated[str, Field(min_length=1, max_length=255)]
    size: Annotated[int, Field(ge=1, le=10 * 1024 * 1024)] = Field(description="Bytes: at most 10 MB.")


class Upload(_Model):
    """Where the file's bytes go: one PUT to `url` with the file as the body, of exactly the size given. Then its
    `id` is sent to POST /v1/conversations/{id}/files, which keeps it once it has been scanned."""

    id: Id
    url: Annotated[str, Field(min_length=1, max_length=4096)]
    expires_in: Annotated[int, Field(ge=1)] = Field(description="Seconds the address is good for.")


class FileRequest(_Model):
    """Body of POST /v1/conversations/{id}/files: keep an uploaded file. While its scan has no verdict the reply is
    `assistant_unavailable` with `retry_after`; asking again is safe."""

    upload: Id
    name: Annotated[str, Field(min_length=1, max_length=255)]


KNOWN_BLOCK_TYPES = ("text", "markdown", "file")


class UnknownBlock(BaseModel):
    """A block type this version does not know, sent by a newer gateway. Shown as its `text`, if it has one."""

    model_config = ConfigDict(strict=True, extra="allow")

    type: Annotated[str, Field(json_schema_extra={"not": {"enum": list(KNOWN_BLOCK_TYPES)}})]
    text: str | None = None


def _block_tag(block: object) -> str:
    kind = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
    return kind if kind in KNOWN_BLOCK_TYPES else "unknown"


type Block = Annotated[
    Annotated[TextBlock, Tag("text")]
    | Annotated[MarkdownBlock, Tag("markdown")]
    | Annotated[FileBlock, Tag("file")]
    | Annotated[UnknownBlock, Tag("unknown")],
    Discriminator(_block_tag),
]


# Errors


class ApiError(_Model):
    """The body of every error response, and the payload of `message.failed`."""

    code: Literal[
        "invalid_request",
        "sign_in_required",
        "session_expired",
        "forbidden",
        "site_not_allowed",
        "not_found",
        "turn_in_progress",
        "conflict",
        "unsafe_file",
        "rate_limited",
        "assistant_unavailable",
        "internal_error",
    ]
    message: str = Field(description="Our own wording. Never text from PF.")
    retryable: bool
    retry_after: Annotated[int, Field(ge=0)] | None = Field(description="Seconds to wait before retrying.")
    reference: Id = Field(description="The correlation ID, shown to the user so support can find the request.")


# Stream events: one server-sent `data:` line each. Heartbeats are comment lines, not events.


class _Event(_Model):
    v: Literal[1]
    seq: Index = Field(description="Starts at 0 for each message and rises by one per event.")
    type: str
    conversation_id: Id
    message_id: Id
    correlation_id: Id


class MessageStarted(_Event):
    """The assistant message exists. The widget shows its working state."""

    type: Literal["message.started"]


class ContentBlockStarted(_Event):
    """A block opens, with whatever it holds so far (for Markdown, empty text)."""

    type: Literal["content_block.started"]
    index: Index
    block: Block


class ContentBlockDelta(_Event):
    """Text to append to the open block."""

    type: Literal["content_block.delta"]
    index: Index
    text: Annotated[str, Field(min_length=1)]


class ContentBlockCompleted(_Event):
    """The whole block. It replaces what the deltas built, so a missed delta is repaired."""

    type: Literal["content_block.completed"]
    index: Index
    block: Block


class MessageCompleted(_Event):
    type: Literal["message.completed"]


class MessageFailed(_Event):
    """The turn failed. Blocks already streamed stay on screen."""

    type: Literal["message.failed"]
    error: ApiError


class SpeechAudio(_Event):
    """A piece of the answer read aloud (M11), for a question sent with `speak`. Pieces arrive in order, after the
    text they read. `audio` is base64 of an MP3 or WAV clip; null when it could not be voiced, so the chat reads
    `text` with the browser's own voice."""

    type: Literal["speech.audio"]
    part: Index
    text: Annotated[str, Field(min_length=1, max_length=3000)]
    audio: Annotated[str, Field(min_length=1, max_length=2_000_000, pattern=r"^[A-Za-z0-9+/]+={0,2}$")] | None


type StreamEvent = Annotated[
    MessageStarted
    | ContentBlockStarted
    | ContentBlockDelta
    | ContentBlockCompleted
    | MessageCompleted
    | MessageFailed
    | SpeechAudio,
    Field(discriminator="type"),
]


# Records returned by the API. PF IDs and the agent version are stored by the history module, never sent.


class Conversation(_Model):
    id: Id
    title: str | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    project_id: Id | None = Field(default=None, description="The project the chat is filed under, if any.")


class Project(_Model):
    """A signed-in visitor's folder of chats."""

    id: Id
    name: Annotated[str, Field(min_length=1, max_length=80)]
    created_at: AwareDatetime
    updated_at: AwareDatetime = Field(description="When the project or a chat in it was last active.")


class ProjectName(_Model):
    """Body of POST /v1/projects and PATCH /v1/projects/{id}."""

    name: Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]


class ProjectPage(_Model):
    """Reply to GET /v1/projects: the visitor's projects, most recently active first."""

    projects: list[Project]


class Filing(_Model):
    """Body of PATCH /v1/conversations/{id}, and optionally of POST /v1/conversations: the project a chat is filed
    under, or null for none. Signed-in visitors only."""

    project_id: Id | None


class Message(_Model):
    id: Id
    role: Literal["user", "assistant"]
    status: Literal["in_progress", "complete", "failed", "stopped"]
    blocks: list[Block]
    error: ApiError | None
    created_at: AwareDatetime
    feedback: Literal["like", "dislike"] | None = Field(default=None, description="The visitor's rating of an answer.")
    pinned: bool = Field(default=False, description="The visitor pinned this answer to find it again.")


class Pin(_Model):
    """A pinned answer, with what was asked and the chat it is in."""

    conversation: Conversation
    question: str | None = Field(description="What the visitor asked, as typed; null if it is not stored.")
    message: Message
    pinned_at: AwareDatetime


class PinPage(_Model):
    """Reply to GET /v1/pins: the visitor's pinned answers, the newest pin first."""

    pins: list[Pin]


class Feedback(_Model):
    """Body of PUT /v1/conversations/{id}/messages/{id}/feedback: the visitor's rating of an answer."""

    rating: Literal["like", "dislike"]
    comment: Annotated[str, Field(max_length=1000)] | None = Field(default=None, description="What could be better.")


type Cursor = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9_.:+-]{1,64}$", description="Opaque. Pass it as `before` for the next page.")
]


class ConversationPage(_Model):
    """Reply to GET /v1/conversations: the visitor's conversations, most recently active first."""

    conversations: list[Conversation]
    next: Cursor | None = Field(description="Null when there are no older conversations.")


class MessagePage(_Model):
    """Reply to GET /v1/conversations/{id}/messages: a page of messages, oldest first, and the page before it."""

    messages: list[Message]
    next: Cursor | None = Field(description="Null when this page starts the conversation.")


# Voice (M11). Languages a visitor may speak and hear: those both speech-to-text and text-to-speech serve.

VOICE_LANGUAGES = (
    "en-GB", "en-US", "en-AU", "en-IN", "en-IE", "en-NZ", "en-ZA",
    "ar-AE", "de-DE", "es-ES", "es-US", "fr-CA", "fr-FR", "hi-IN", "it-IT",
    "ja-JP", "ko-KR", "nl-NL", "pt-BR", "pt-PT", "zh-CN",
)  # fmt: skip
type VoiceLanguage = Literal[VOICE_LANGUAGES]  # type: ignore[valid-type]


class VoiceConsent(_Model):
    """Body of POST /v1/voice/consent: the visitor accepted the voice notice before their first recording."""

    version: Annotated[int, Field(ge=1)] = Field(description="The version of the notice they read.")
    engine: Literal["service", "browser", "device"] = Field(
        description="Who hears their voice: our speech service, the browser maker's servers, or only their device."
    )


class ListenRequest(_Model):
    """Body of POST /v1/voice/listen: the visitor is about to speak, in this language."""

    language: VoiceLanguage


class ListenLink(_Model):
    """A WebSocket address at the speech service, for one utterance. The browser sends 16 kHz, 16-bit, mono
    little-endian PCM there in AWS's event-stream frames and reads what was heard from the events it sends back."""

    url: Annotated[str, Field(min_length=1, max_length=4096)]
    expires_in: Annotated[int, Field(ge=1)] = Field(description="Seconds in which the socket must be opened.")


# Public widget configuration: display settings only. Domains, identity, limits and PF details stay private (R13).


class WidgetConfig(_Model):
    v: Literal[1]
    widget_id: Id
    title: Annotated[str, Field(min_length=1, max_length=80)]
    welcome_message: Annotated[str, Field(min_length=1, max_length=1000)] | None
    suggested_prompts: Annotated[list[Annotated[str, Field(min_length=1, max_length=200)]], Field(max_length=4)]
    ai_notice: Annotated[str, Field(min_length=1, max_length=500)] | None = Field(
        description="Null means the widget's own wording."
    )
    brand_color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
    logo_url: Annotated[str, Field(pattern=r"^https://[!-~]+$", max_length=2048)] | None
    avatar: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = Field(
        default=None,
        description="The assistant's picture, uploaded through the admin API: the SHA-256 of an image served at "
        "/v1/images/{avatar}. The launcher and the chat show it; null shows the chat glyph.",
    )
    greeting: Annotated[str, Field(min_length=1, max_length=120)] | None = Field(
        default=None, description='A short line shown once beside the closed launcher, such as "Hi, I\'m Eva."'
    )
    color_scheme: Literal["light", "dark", "auto"]
    launcher_position: Literal["bottom-right", "bottom-left"]
    history_enabled: bool
    attachments_enabled: bool = Field(
        default=False, description="Visitors may attach doc, docx, pdf, jpg, jpeg and png files to a question."
    )
    voice_enabled: bool = Field(default=False, description="Visitors may speak questions and hear answers (M11).")
    voice_languages: Annotated[list[VoiceLanguage], Field(min_length=1, max_length=len(VOICE_LANGUAGES))] = Field(
        default_factory=lambda: ["en-GB"],
        description="The languages visitors may speak and hear, the first being the default.",
    )
    browser_speech: Literal["never", "on_device", "allowed"] = Field(
        default="on_device",
        description="Whether the chat may use the browser's own speech recognition: never; only where it runs on "
        "the device, so no audio leaves it; or also where the browser maker's servers recognise it.",
    )


# API requests and replies. The gateway (M4) implements them; the chat (M2) calls them.


class SessionRequest(_Model):
    """Body of POST /v1/sessions. A signed-in visitor brings the token the host signed for them; anyone else, null."""

    widget_id: Id
    host_token: Annotated[str, Field(min_length=1, max_length=8192)] | None


class Session(_Model):
    """Reply to POST /v1/sessions. The token is opaque to the browser and goes back as `Authorization: Bearer`."""

    token: Annotated[str, Field(min_length=1, max_length=4096)]
    expires_in: Annotated[int, Field(gt=0)] = Field(description="Seconds until the token expires.")


class SendMessage(_Model):
    """Body of POST /v1/conversations/{id}/messages. The reply streams StreamEvent lines, with `: ping` heartbeats."""

    text: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")] = Field(
        description="What the visitor typed: 1 to 4,000 characters, not only spaces."
    )
    client_message_id: Id = Field(
        description="Chosen by the chat. Sending again with the same ID returns the same reply."
    )
    attachments: Annotated[list[Id], Field(max_length=5)] = Field(
        default_factory=list, description="Files uploaded to this conversation, sent with the question: at most 5."
    )
    speak: VoiceLanguage | None = Field(
        default=None, description="Read the answer aloud in this language, as `speech.audio` events (M11)."
    )


PUBLIC_TYPES = {
    "Block": Block,
    "StreamEvent": StreamEvent,
    "ApiError": ApiError,
    "Conversation": Conversation,
    "Message": Message,
    "ConversationPage": ConversationPage,
    "MessagePage": MessagePage,
    "WidgetConfig": WidgetConfig,
    "SessionRequest": SessionRequest,
    "Session": Session,
    "SendMessage": SendMessage,
    "Feedback": Feedback,
    "Project": Project,
    "ProjectName": ProjectName,
    "ProjectPage": ProjectPage,
    "Filing": Filing,
    "Pin": Pin,
    "PinPage": PinPage,
    "VoiceConsent": VoiceConsent,
    "UploadRequest": UploadRequest,
    "Upload": Upload,
    "FileRequest": FileRequest,
    "ListenRequest": ListenRequest,
    "ListenLink": ListenLink,
}
ADAPTERS = {name: TypeAdapter(kind) for name, kind in PUBLIC_TYPES.items()}


class _SchemaGenerator(GenerateJsonSchema):
    # Property titles would become stray type aliases in the generated TypeScript.
    def field_title_should_be_set(self, schema) -> bool:
        return False


def json_schema() -> dict:
    refs, top = TypeAdapter.json_schemas(
        [(name, "validation", adapter) for name, adapter in ADAPTERS.items()],
        title="Protocol",
        schema_generator=_SchemaGenerator,
    )
    # The root accepts any public type, so the TypeScript generator emits a named type for each.
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **top,
        "anyOf": [refs[(name, "validation")] for name in PUBLIC_TYPES],
    }


def schema_text() -> str:
    return json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    SCHEMA_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_FILE.write_text(schema_text(), encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE}")
