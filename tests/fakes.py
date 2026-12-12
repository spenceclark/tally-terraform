"""An in-memory stand-in for the Managed Agents sessions API, with a scripted agent.

It implements only what `tally.client` uses: sessions create / retrieve / list, and events send /
stream / list. The "agent" plays a fixed script per user message: tool calls (waiting for the
client's result before going on), bash runs and text. It does not react to rejections; a test that
wants a corrected answer scripts the second call too.
"""

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2  # the HTTP client anthropic 2.x is built on

type Step = tuple[str, ...] | tuple[str, str, dict[str, Any]]
type Script = Callable[[str], list[Step]]

_ids = count(1)
_clock = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def tick() -> datetime:
    global _clock
    _clock += timedelta(seconds=1)
    return _clock


def event(type_: str, **fields: Any) -> SimpleNamespace:
    return SimpleNamespace(id=f"sevt_{next(_ids)}", type=type_, **fields)


def text_content(text: str) -> list[SimpleNamespace]:
    return [SimpleNamespace(type="text", text=text)]


def idle(reason: str) -> SimpleNamespace:
    return event("session.status_idle", stop_reason=SimpleNamespace(type=reason))


@dataclass
class FakeSession:
    id: str
    title: str | None
    agent: SimpleNamespace
    created_at: datetime
    updated_at: datetime
    script: Script
    log: list[SimpleNamespace] = field(default_factory=list[SimpleNamespace])
    remaining: list[Step] = field(default_factory=list[Step])
    waiting_for: str | None = None  # the custom_tool_use id the agent is waiting on
    verdicts: dict[str, str] = field(default_factory=dict[str, str])
    usage: SimpleNamespace = field(
        default_factory=lambda: SimpleNamespace(
            list_cost=SimpleNamespace(amount="2"),
            input_tokens=100,
            cache_read_input_tokens=0,
            cache_creation=None,
            output_tokens=50,
            active_seconds=3.0,
        )
    )

    def play(self) -> None:
        """Run the script until it waits on the client or ends the turn."""
        while self.remaining:
            step = self.remaining.pop(0)
            match step:
                case ("tool", str(name), dict(data)):
                    use = event("agent.custom_tool_use", name=name, input=data)
                    self.log += [use, idle("requires_action")]
                    self.waiting_for = use.id
                    return
                case ("bash",):
                    self.log.append(event("agent.tool_use", name="bash", input={}))
                case ("text", str(text)):
                    self.log.append(event("agent.message", content=text_content(text)))
                case _:
                    raise ValueError(f"bad step {step!r}")
        self.log.append(idle("end_turn"))
        self.updated_at = tick()


class FakeEvents:
    def __init__(self, sessions: FakeSessions):
        self._sessions = sessions

    def send(self, *, session_id: str, events: list[dict[str, Any]]) -> SimpleNamespace:
        s = self._sessions.get(session_id)
        sent: list[SimpleNamespace] = []
        for e in events:
            if e["type"] == "user.message":
                text = "".join(b["text"] for b in e["content"])
                ev = event("user.message", content=text_content(text))
                s.log.append(ev)
                sent.append(ev)
                s.remaining = list(s.script(text))
                s.play()
            elif e["type"] == "user.custom_tool_result":
                verdict = "".join(b["text"] for b in e["content"])
                ev = event(
                    "user.custom_tool_result",
                    custom_tool_use_id=e["custom_tool_use_id"],
                    content=text_content(verdict),
                )
                s.log.append(ev)
                sent.append(ev)
                s.verdicts[e["custom_tool_use_id"]] = verdict
                if s.waiting_for == e["custom_tool_use_id"]:
                    s.waiting_for = None
                    s.play()
        return SimpleNamespace(data=sent)

    @contextmanager
    def stream(self, *, session_id: str) -> Generator[Iterator[SimpleNamespace]]:
        s = self._sessions.get(session_id)
        start = len(s.log)

        def follow() -> Iterator[SimpleNamespace]:
            i = start
            while i < len(s.log):  # the log grows while the client answers tool calls
                yield s.log[i]
                i += 1

        yield follow()

    def list(self, *, session_id: str, order: str = "asc") -> list[SimpleNamespace]:
        log = list(self._sessions.get(session_id).log)
        return log if order == "asc" else log[::-1]


class FakeSessions:
    def __init__(self, script: Script):
        self.script = script
        self.by_id: dict[str, FakeSession] = {}
        self.events = FakeEvents(self)
        self.created: list[dict[str, Any]] = []

    def get(self, session_id: str) -> FakeSession:
        if session_id not in self.by_id:
            # Like the real API (seen in Phase 0): an unknown session ID is a 400, not a 404.
            request = httpx2.Request("GET", f"https://api.anthropic.com/v1/sessions/{session_id}")
            raise anthropic.BadRequestError(
                "invalid session id", response=httpx2.Response(400, request=request), body=None
            )
        return self.by_id[session_id]

    def add(self, agent_id: str, version: int, title: str | None = None) -> FakeSession:
        now = tick()
        s = FakeSession(
            id=f"sesn_{next(_ids):04d}",
            title=title,
            agent=SimpleNamespace(id=agent_id, version=version),
            created_at=now,
            updated_at=now,
            script=self.script,
        )
        self.by_id[s.id] = s
        return s

    def create(self, **kwargs: Any) -> FakeSession:
        self.created.append(kwargs)
        return self.add(kwargs["agent"]["id"], kwargs["agent"]["version"], kwargs.get("title"))

    def retrieve(self, session_id: str) -> FakeSession:
        return self.get(session_id)

    def list(self, *, agent_id: str, order: str = "desc", limit: int = 50) -> SimpleNamespace:
        found = [s for s in self.by_id.values() if s.agent.id == agent_id]
        found.sort(key=lambda s: s.updated_at, reverse=order == "desc")
        return SimpleNamespace(data=found[:limit])


class FakeAnthropic:
    def __init__(self, script: Script):
        self.sessions = FakeSessions(script)
        self.beta = SimpleNamespace(sessions=self.sessions)

    def with_options(self, **_: Any) -> FakeAnthropic:
        return self

    def as_client(self) -> anthropic.Anthropic:
        return cast(anthropic.Anthropic, self)


# A ready-made script: the README's even split, done properly.
EVEN_SPLIT = "Alice paid £60 for dinner for Alice, Bob and Cara."
LEDGER: dict[str, Any] = {
    "people": ["Alice", "Bob", "Cara"],
    "currency": "GBP",
    "assumptions": [],
    "repayments": [],
    "expenses": [
        {
            "description": "dinner",
            "amount": "60.00",
            "paid_by": "Alice",
            "split_between": ["Alice", "Bob", "Cara"],
        }
    ],
}
SETTLEMENT: dict[str, Any] = {
    "transfers": [
        {"from_person": "Bob", "to_person": "Alice", "amount": "20.00"},
        {"from_person": "Cara", "to_person": "Alice", "amount": "20.00"},
    ],
    "explanation": "Bob and Cara each pay Alice £20.",
}
REPLY = "Bob pays Alice £20.00 and Cara pays Alice £20.00."


def tally_script(message: str) -> list[Step]:
    """Settle a new spending message; answer a follow-up from what's known."""
    if "paid" in message:
        return [
            ("tool", "record_ledger", LEDGER),
            ("bash",),
            ("tool", "submit_settlement", SETTLEMENT),
            ("text", REPLY),
        ]
    return [("text", "Bob and Cara owe the same: £20 each.")]
