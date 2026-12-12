"""The web front end: a JSON API plus one chat page, over Managed Agents sessions.

    uv run tally serve            # then open http://127.0.0.1:8000

Ported from the self-hosted Tally, where conversations lived in SQLite. Here a conversation *is* a
session: the platform keeps its history, so the app keeps nothing and any pod can serve any request.

    GET  /                                  the chat page (static/index.html)
    GET  /healthz                           liveness and readiness
    GET  /version                           what this release is: commit and agent version
    GET  /api/conversations                 this agent's sessions, most recent first
    POST /api/conversations                 start a session with its first question
    GET  /api/conversations/{id}            its messages
    POST /api/conversations/{id}/messages   ask the agent, get the reply

A pod only continues conversations created with its own agent version (see `ensure_compatible`).
The session pinned its version at creation, and this release's checks only understand this
version's tool contract, so an older conversation is read-only here, and vice versa.
"""

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated

import anthropic
import logfire
from fastapi import FastAPI, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from tally.client import ChatMessage, Conversation, Turn
from tally.models import Repayment
from tally.settings import Settings

INDEX_PAGE = Path(__file__).parent / "static" / "index.html"
TITLE_LENGTH = 60

type SessionId = Annotated[
    str, PathParam(pattern=r"^sesn_[A-Za-z0-9]{1,64}$", description="A session ID, 'sesn_...'")
]


class HideHealthChecks(logging.Filter):
    """Drops /healthz from uvicorn's access log: Kubernetes probes it every few seconds, which
    would otherwise be nearly every line. (uvicorn's access record args are
    `(client, method, path, http_version, status)`.)"""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) >= 3 and args[2] == "/healthz")


class Release(BaseModel):
    """What this pod is running. Smoke tests compare it with what the workflow deployed."""

    commit: str
    agent_id: str
    agent_version: int
    environment_id: str


class ConversationSummary(BaseModel):
    """One row of the sidebar."""

    id: str
    title: str | None
    updated_at: datetime
    agent_version: int
    writable: bool = Field(description="Whether this release can continue it")


class ConversationDetail(BaseModel):
    id: str
    title: str | None
    agent_version: int
    writable: bool
    messages: list[ChatMessage]
    repaid: list[Repayment] = Field(
        description="Repayments in the conversation's current ledger. Empty when there's no "
        "ledger, or it was recorded under an older contract this release can't read"
    )


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class Reply(BaseModel):
    id: str
    reply: str
    agent_version: int
    rejections: list[str] = Field(description="Answers the client's checks sent back this turn")
    used_sandbox: bool
    settled: bool = Field(description="The turn ended with an accepted settlement or questions")
    repaid: list[Repayment] = Field(description="Repayments the settlement took into account")


def repaid(convo: Conversation) -> list[Repayment]:
    return list(convo.ledger.repayments) if convo.ledger is not None else []


def short_title(question: str) -> str:
    line = " ".join(question.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1].rstrip() + "…"


def create_app(
    settings: Settings,
    *,
    client_factory: Callable[[], anthropic.Anthropic] = anthropic.Anthropic,
    observability: bool = True,
) -> FastAPI:
    """Build the app. Tests pass a fake client and `observability=False`."""
    client = client_factory().with_options(timeout=settings.request_timeout_seconds)
    app = FastAPI(title="Tally", description="Chat with Tally, a managed agent.")
    if observability:
        logfire.instrument_fastapi(app, excluded_urls="/healthz")

    def compatible(convo: Conversation) -> bool:
        return convo.agent_version == settings.agent_version

    def ensure_compatible(convo: Conversation) -> None:
        if not compatible(convo):
            raise HTTPException(
                409,
                f"This chat was started on agent v{convo.agent_version}. This release talks to "
                f"agent v{settings.agent_version}, so it can show the chat but not continue it. "
                "Start a new chat.",
            )

    @contextmanager
    def platform_errors() -> Generator[None]:
        try:
            yield
        except anthropic.NotFoundError as e:
            raise HTTPException(404, "No such conversation") from e
        except anthropic.APIError as e:
            raise HTTPException(502, f"The agent platform returned an error: {e}") from e

    def open_session(session_id: str) -> Conversation:
        try:
            convo = Conversation.open(client, session_id)
        except anthropic.BadRequestError as e:
            # The platform answers 400, not 404, for an ID that doesn't exist (seen live, Phase 0).
            raise HTTPException(404, "No such conversation") from e
        if convo.agent_id != settings.agent_id:
            raise HTTPException(404, "No such conversation")  # another agent's session
        return convo

    def reply(convo: Conversation, turn: Turn) -> Reply:
        return Reply(
            id=convo.session_id,
            reply=turn.reply,
            agent_version=convo.agent_version,
            rejections=turn.rejections,
            used_sandbox=turn.used_sandbox,
            settled=turn.output is not None,
            repaid=repaid(convo),
        )

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(INDEX_PAGE)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> Release:
        return Release(
            commit=settings.commit,
            agent_id=settings.agent_id,
            agent_version=settings.agent_version,
            environment_id=settings.environment_id,
        )

    @app.get("/api/conversations")
    def list_conversations() -> list[ConversationSummary]:
        with platform_errors():
            sessions = client.beta.sessions.list(agent_id=settings.agent_id, order="desc", limit=50)
            return [
                ConversationSummary(
                    id=s.id,
                    title=s.title,
                    updated_at=s.updated_at,
                    agent_version=s.agent.version,
                    writable=s.agent.version == settings.agent_version,
                )
                for s in sessions.data
            ]

    @app.post("/api/conversations", status_code=201)
    def new_conversation(body: Question) -> Reply:
        with platform_errors():
            convo = Conversation.start(client, settings, title=short_title(body.question))
            return reply(convo, convo.send(body.question))

    @app.get("/api/conversations/{session_id}")
    def get_conversation(session_id: SessionId) -> ConversationDetail:
        with platform_errors():
            convo = open_session(session_id).load()
            return ConversationDetail(
                id=convo.session_id,
                title=convo.title,
                agent_version=convo.agent_version,
                writable=compatible(convo),
                messages=convo.messages,
                repaid=repaid(convo),
            )

    @app.post("/api/conversations/{session_id}/messages")
    def post_message(session_id: SessionId, body: Question) -> Reply:
        with platform_errors():
            convo = open_session(session_id)
            ensure_compatible(convo)
            return reply(convo, convo.send(body.question))

    return app
