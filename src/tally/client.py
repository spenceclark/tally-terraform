"""The thin client: one Managed Agents session per conversation.

Anthropic runs the agent loop, the container and the conversation history. This file:

1. Creates sessions pinned to the agent version this release was deployed with (`Settings`).
2. Sends the user's messages and follows the agent's events until the turn ends.
3. Answers the agent's custom tool calls. Their inputs are structured answers, so Tally's Pydantic
   models and checks live here: a bad ledger or settlement goes back to the agent as the tool
   result, and the agent fixes it.

Nothing is kept between requests. Every request rebuilds the client's state (what the user said, the
accepted ledger) from the session's event history, so any pod can serve any conversation and a pod
can die mid-turn: the next request finds the turn unfinished and completes it.
"""

import contextlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

import anthropic
from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from tally.models import Ledger, NeedsClarification, Settlement
from tally.settings import Settings

MAX_REJECTIONS = 3  # per tool per turn
ACCEPTED = "Accepted."

tracer = trace.get_tracer("tally")

type Output = Settlement | NeedsClarification
type OnText = Callable[[str], None]


def _ignore(_: str) -> None:
    pass


class ChatMessage(BaseModel):
    """One chat bubble: what the user said, or everything the agent said back in that turn."""

    role: Literal["user", "assistant"]
    text: str


@dataclass
class Turn:
    """What one user message produced."""

    reply: str = ""
    output: Output | None = None
    used_sandbox: bool = False
    rejections: list[str] = field(default_factory=list[str])
    stop_reason: str = ""

    def add_reply(self, text: str) -> None:
        self.reply = f"{self.reply}\n\n{text}" if self.reply else text


@dataclass
class Usage:
    cost_usd: Decimal  # the platform's list cost, rounded to the cent
    input_tokens: int  # uncached
    cache_read_tokens: int
    cache_write_tokens: int
    output_tokens: int
    active_seconds: float

    def priced_usd(self) -> Decimal:
        """Tokens at Sonnet 5.5 list prices plus session runtime at $0.08 an hour, unrounded."""
        per_m = Decimal(1_000_000)
        return (
            self.input_tokens * Decimal(2) / per_m
            + self.cache_read_tokens * Decimal("0.10") / per_m
            + self.cache_write_tokens * Decimal("2.50") / per_m
            + self.output_tokens * Decimal(10) / per_m
            + Decimal(str(self.active_seconds)) * Decimal("0.08") / 3600
        )


class Rejected(Exception):
    """A structured answer that parses but is wrong. The message goes back to the agent."""


class Conversation:
    """A conversation with Tally, backed by one session."""

    def __init__(self, client: anthropic.Anthropic, session: Any):
        self.client = client
        self.session_id: str = session.id
        self.title: str | None = session.title
        # The agent and version the session was created with. They never change for this session.
        self.agent_id: str = session.agent.id
        self.agent_version: int = session.agent.version
        self.messages: list[ChatMessage] = []
        self.ledger: Ledger | None = None
        self.output: Output | None = None
        self._user_texts: list[str] = []
        self._seen: set[str] = set()
        self._answered: set[str] = set()

    @classmethod
    def start(
        cls, client: anthropic.Anthropic, settings: Settings, title: str = "Tally"
    ) -> Conversation:
        session = client.beta.sessions.create(
            agent={"type": "agent", "id": settings.agent_id, "version": settings.agent_version},
            environment_id=settings.environment_id,
            title=title,
            budget={
                "type": "limit",
                "max_list_cost": {"amount": str(settings.budget_cents), "currency": "USD"},
            },
            metadata={"app": "tally", "commit": settings.commit},
        )
        return cls(client, session)

    @classmethod
    def open(cls, client: anthropic.Anthropic, session_id: str) -> Conversation:
        """An existing session. Call `load()` for its messages, or `send()` to carry on."""
        return cls(client, client.beta.sessions.retrieve(session_id))

    # Reading

    def load(self) -> Conversation:
        """Rebuild the conversation from the session's history, without changing anything."""
        self._replay(self._history())
        return self

    def usage(self) -> Usage:
        u = self.client.beta.sessions.retrieve(self.session_id).usage
        writes = getattr(u, "cache_creation", None)
        return Usage(
            cost_usd=Decimal(u.list_cost.amount if u.list_cost else 0) / 100,
            input_tokens=u.input_tokens or 0,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=(getattr(writes, "ephemeral_5m_input_tokens", 0) or 0)
            + (getattr(writes, "ephemeral_1h_input_tokens", 0) or 0),
            output_tokens=u.output_tokens or 0,
            active_seconds=float(u.active_seconds or 0),
        )

    # Writing

    def send(self, text: str, on_text: OnText = _ignore) -> Turn:
        """Send a message and run the turn to the end, answering tool calls on the way.

        If an earlier turn never finished (the pod serving it died), finish that one first.
        """
        attributes = {"anthropic.session.id": self.session_id}
        with (
            tracer.start_as_current_span("tally turn", attributes=attributes),
            self.client.beta.sessions.events.stream(session_id=self.session_id) as stream,
        ):
            self._catch_up(stream, _ignore)
            self._user_texts.append(text)
            self.messages.append(ChatMessage(role="user", text=text))
            sent = self.client.beta.sessions.events.send(
                session_id=self.session_id,
                events=[{"type": "user.message", "content": [{"type": "text", "text": text}]}],
            )
            created: list[Any] = getattr(sent, "data", None) or []
            self._seen.update(str(e.id) for e in created)
            return self._drive(stream, on_text, Turn())

    def resume(self, on_text: OnText = _ignore) -> Turn:
        """Finish a turn that a client abandoned (crash, pod restart). The whole turn's reply,
        including text from before the crash, is in the returned Turn."""
        attributes = {"anthropic.session.id": self.session_id}
        with (
            tracer.start_as_current_span("tally resume", attributes=attributes),
            self.client.beta.sessions.events.stream(session_id=self.session_id) as stream,
        ):
            return self._catch_up(stream, on_text)

    # Rebuilding from history

    def _history(self) -> list[Any]:
        return list(self.client.beta.sessions.events.list(session_id=self.session_id, order="asc"))

    def _catch_up(self, stream: Iterable[Any], on_text: OnText) -> Turn:
        """Replay the history (the stream is already open, so nothing is missed in between),
        then answer whatever the agent is waiting on and follow the turn to its end."""
        history = self._history()
        turn, unanswered = self._replay(history)
        if _turn_over(history):
            return turn
        for event in unanswered:
            self._answer(event, turn)
        return self._drive(stream, on_text, turn)

    def _replay(self, history: list[Any]) -> tuple[Turn, list[Any]]:
        """Restore state from the event log. Tool calls that already have a result are not checked
        again: the recorded verdict stands. Calls still waiting for one are returned."""
        self.messages, self._user_texts = [], []
        self.ledger = self.output = None
        verdicts = {
            e.custom_tool_use_id: _text(e.content)
            for e in history
            if e.type == "user.custom_tool_result"
        }
        self._answered.update(verdicts)
        turn, unanswered = Turn(), list[Any]()
        for event in history:
            self._seen.add(event.id)
            if event.type == "user.message":
                text = _text(event.content)
                self._user_texts.append(text)
                self.messages.append(ChatMessage(role="user", text=text))
                turn = Turn()  # a new turn starts with each user message
            elif event.type == "agent.custom_tool_use" and event.id in verdicts:
                self._restore(event.name, event.input, verdicts[event.id], turn)
            elif event.type == "agent.custom_tool_use":
                unanswered.append(event)
            else:
                self._observe(event, turn, _ignore)
        return turn, unanswered

    def _restore(self, name: str, data: dict[str, Any], verdict: str, turn: Turn) -> None:
        if verdict != ACCEPTED:
            turn.rejections.append(f"{name}: {verdict.removeprefix('Rejected: ')}")
            return
        # A failure means another contract version wrote it; this pod won't continue it anyway.
        with contextlib.suppress(KeyError, ValidationError):
            self._apply(TOOL_MODELS[name].model_validate(data), turn)

    # The live event loop

    def _drive(self, stream: Iterable[Any], on_text: OnText, turn: Turn) -> Turn:
        for event in stream:
            if event.id not in self._seen:
                self._seen.add(event.id)
                if event.type == "agent.custom_tool_use":
                    if event.id not in self._answered:
                        self._answer(event, turn)
                else:
                    self._observe(event, turn, on_text)
            if event.type == "session.status_terminated":
                turn.stop_reason = "terminated"
                break
            if event.type == "session.status_idle" and _stop_reason(event) != "requires_action":
                turn.stop_reason = _stop_reason(event) or "idle"
                break
        return turn

    def _observe(self, event: Any, turn: Turn, on_text: OnText) -> None:
        if event.type == "agent.message":
            text = _text(event.content)
            turn.add_reply(text)
            if self.messages and self.messages[-1].role == "assistant":
                last = self.messages[-1]
                self.messages[-1] = ChatMessage(role="assistant", text=f"{last.text}\n\n{text}")
            else:
                self.messages.append(ChatMessage(role="assistant", text=text))
            on_text(text)
        elif event.type == "agent.tool_use" and event.name == "bash":
            turn.used_sandbox = True
        elif event.type == "session.error":
            turn.rejections.append(f"session error: {getattr(event, 'error', event)}")

    def _answer(self, event: Any, turn: Turn) -> None:
        verdict = self._check(event.name, event.input, turn)
        self.client.beta.sessions.events.send(
            session_id=self.session_id,
            events=[
                {
                    "type": "user.custom_tool_result",
                    "custom_tool_use_id": event.id,
                    "content": [{"type": "text", "text": verdict}],
                }
            ],
        )
        self._answered.add(event.id)

    # Tally's checks, on the client side

    def _check(self, name: str, data: dict[str, Any], turn: Turn) -> str:
        with tracer.start_as_current_span(f"validate {name}") as span:
            verdict = self._verdict(name, data, turn)
            span.set_attribute("tally.result", verdict)
            return verdict

    def _verdict(self, name: str, data: dict[str, Any], turn: Turn) -> str:
        if sum(r.startswith(f"{name}:") for r in turn.rejections) >= MAX_REJECTIONS:
            return (
                f"Rejected {MAX_REJECTIONS} times. Stop, and tell the user you couldn't settle "
                "this reliably."
            )
        try:
            self._apply(self._parse(name, data), turn)
            return ACCEPTED
        except ValidationError as e:
            problem = "; ".join(
                f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()
            )
        except Rejected as e:
            problem = str(e)
        turn.rejections.append(f"{name}: {problem}")
        return f"Rejected: {problem}"

    def _parse(self, name: str, data: dict[str, Any]) -> Ledger | Output:
        if name not in TOOL_MODELS:
            raise Rejected(f"Unknown tool {name!r}.")
        parsed = TOOL_MODELS[name].model_validate(data)
        if isinstance(parsed, Ledger):
            allowed = allowed_amounts(" ".join(self._user_texts))
            amounts = [e.amount for e in parsed.expenses] + [r.amount for r in parsed.repayments]
            for amount in amounts:
                if amount not in allowed:
                    raise Rejected(
                        f"{amount} isn't in the message. Record each amount as written, "
                        "or as quantity * unit price; never add separate amounts together."
                    )
        elif isinstance(parsed, Settlement):
            if self.ledger is None:
                raise Rejected("No ledger recorded yet. Call record_ledger first.")
            expected, actual = self.ledger.net_balances(), parsed.net_balances()
            if actual != expected:
                zero = Decimal(0)
                wrong = [
                    f"{who} should be {expected.get(who, zero)} "
                    f"but your transfers give {actual.get(who, zero)}"
                    for who in sorted(expected.keys() | actual.keys())
                    if expected.get(who, zero) != actual.get(who, zero)
                ]
                raise Rejected("Balances don't match the ledger: " + "; ".join(wrong))
        return parsed

    def _apply(self, parsed: Ledger | Output, turn: Turn) -> None:
        if isinstance(parsed, Ledger):
            self.ledger = parsed
        else:
            if isinstance(parsed, NeedsClarification):
                self.ledger = None
            self.output = turn.output = parsed


# The custom tools and the model each one's input must validate as. tests/test_contract.py checks
# these against the JSON schemas in agent/tools/, which Terraform sends to the platform.
TOOL_MODELS: dict[str, type[Ledger | Settlement | NeedsClarification]] = {
    "record_ledger": Ledger,
    "submit_settlement": Settlement,
    "ask_questions": NeedsClarification,
}


def _stop_reason(event: Any) -> str | None:
    return getattr(getattr(event, "stop_reason", None), "type", None)


def _turn_over(history: list[Any]) -> bool:
    """Has the latest turn finished? A session with no messages has nothing to finish."""
    if not any(e.type == "user.message" for e in history):
        return True
    for event in reversed(history):
        if event.type == "session.status_idle":
            return _stop_reason(event) != "requires_action"
        if event.type == "session.status_terminated":
            return True
        if event.type.startswith(("agent.", "user.", "span.")):
            return False
    return False


def _text(content: Any) -> str:
    blocks: list[Any] = list(content or [])
    return "".join(str(b.text) for b in blocks if getattr(b, "type", "") == "text")


def allowed_amounts(text: str) -> set[Decimal]:
    """Amounts written in the text, plus quantity * price ('50 litres at £1.92' -> 96.00)."""
    numbers = {Decimal(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    return numbers | {(a * b).quantize(Decimal("0.01")) for a in numbers for b in numbers}
