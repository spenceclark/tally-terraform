"""The session client against the fake platform: pinning, checks, and rebuilding from history."""

import copy
from decimal import Decimal
from typing import Any

import pytest

from tally.client import ACCEPTED, Conversation
from tally.models import Settlement
from tally.settings import Settings

from .fakes import EVEN_SPLIT, LEDGER, REPLY, SETTLEMENT, FakeAnthropic, Step, tally_script


@pytest.fixture
def settings() -> Settings:
    return Settings(
        agent_id="agent_test",
        agent_version=2,
        environment_id="env_test",
        request_timeout_seconds=120,
    )


def verdicts(fake: FakeAnthropic, session_id: str) -> list[str]:
    return list(fake.sessions.by_id[session_id].verdicts.values())


def test_a_new_session_is_pinned_to_the_release_agent_version(settings: Settings) -> None:
    fake = FakeAnthropic(tally_script)
    convo = Conversation.start(fake.as_client(), settings, title="t")
    [created] = fake.sessions.created
    assert created["agent"] == {"type": "agent", "id": "agent_test", "version": 2}
    assert created["environment_id"] == "env_test"
    assert created["budget"]["max_list_cost"] == {"amount": "50", "currency": "USD"}
    assert convo.agent_version == 2


def test_a_turn_settles_and_every_answer_is_accepted(settings: Settings) -> None:
    fake = FakeAnthropic(tally_script)
    convo = Conversation.start(fake.as_client(), settings)
    turn = convo.send(EVEN_SPLIT)
    assert turn.stop_reason == "end_turn"
    assert turn.reply == REPLY
    assert turn.used_sandbox
    assert turn.rejections == []
    assert isinstance(turn.output, Settlement)
    assert turn.output.net_balances() == {"Alice": Decimal(40), "Bob": -20, "Cara": -20}
    assert verdicts(fake, convo.session_id) == [ACCEPTED, ACCEPTED]


def test_an_amount_not_in_the_message_is_rejected_and_the_retry_accepted(
    settings: Settings,
) -> None:
    made_up = copy.deepcopy(LEDGER)
    made_up["expenses"][0]["amount"] = "66.00"

    def script(message: str) -> list[Step]:
        return [
            ("tool", "record_ledger", made_up),
            ("tool", "record_ledger", LEDGER),
            ("tool", "submit_settlement", SETTLEMENT),
            ("text", REPLY),
        ]

    fake = FakeAnthropic(script)
    convo = Conversation.start(fake.as_client(), settings)
    turn = convo.send(EVEN_SPLIT)
    first, *rest = verdicts(fake, convo.session_id)
    assert first.startswith("Rejected: 66.00 isn't in the message")
    assert rest == [ACCEPTED, ACCEPTED]
    assert len(turn.rejections) == 1
    assert isinstance(turn.output, Settlement)


def test_transfers_that_dont_balance_are_rejected(settings: Settings) -> None:
    wrong: dict[str, Any] = copy.deepcopy(SETTLEMENT)
    wrong["transfers"][1]["amount"] = "10.00"
    fake = FakeAnthropic(
        lambda _: [("tool", "record_ledger", LEDGER), ("tool", "submit_settlement", wrong)]
    )
    convo = Conversation.start(fake.as_client(), settings)
    turn = convo.send(EVEN_SPLIT)
    assert verdicts(fake, convo.session_id)[1].startswith(
        "Rejected: Balances don't match the ledger: Alice should be 40.00"
    )
    assert turn.output is None


def test_a_settlement_without_a_ledger_is_rejected(settings: Settings) -> None:
    fake = FakeAnthropic(lambda _: [("tool", "submit_settlement", SETTLEMENT)])
    convo = Conversation.start(fake.as_client(), settings)
    convo.send(EVEN_SPLIT)
    [verdict] = verdicts(fake, convo.session_id)
    assert verdict == "Rejected: No ledger recorded yet. Call record_ledger first."


def test_a_later_request_rebuilds_the_ledger_from_history(settings: Settings) -> None:
    """Request 1 records the ledger; request 2 (another pod, say) only settles. The ledger it
    checks against comes from the session's history, not from memory."""
    steps: dict[str, list[Step]] = {
        EVEN_SPLIT: [("tool", "record_ledger", LEDGER), ("text", "Got it.")],
        "Settle it": [("tool", "submit_settlement", SETTLEMENT), ("text", REPLY)],
    }
    fake = FakeAnthropic(lambda m: steps[m])
    first = Conversation.start(fake.as_client(), settings)
    first.send(EVEN_SPLIT)

    second = Conversation.open(fake.as_client(), first.session_id)
    turn = second.send("Settle it")
    assert verdicts(fake, first.session_id) == [ACCEPTED, ACCEPTED]
    assert isinstance(turn.output, Settlement)
    assert [m.role for m in second.messages] == ["user", "assistant", "user", "assistant"]


def test_a_turn_abandoned_mid_way_is_finished_by_the_next_request(settings: Settings) -> None:
    """The pod died after sending the message: the agent called record_ledger and is waiting.
    The next request answers it, lets that turn finish, then sends its own message."""
    fake = FakeAnthropic(tally_script)
    session = fake.sessions.add("agent_test", 2)
    fake.sessions.events.send(
        session_id=session.id,
        events=[{"type": "user.message", "content": [{"type": "text", "text": EVEN_SPLIT}]}],
    )
    assert session.waiting_for is not None

    convo = Conversation.open(fake.as_client(), session.id)
    turn = convo.send("Who owes the most?")
    assert verdicts(fake, session.id) == [ACCEPTED, ACCEPTED]
    assert turn.reply == "Bob and Cara owe the same: £20 each."
    assert [m.text for m in convo.messages if m.role == "assistant"] == [
        REPLY,
        "Bob and Cara owe the same: £20 each.",
    ]


def test_resume_finishes_an_abandoned_turn(settings: Settings) -> None:
    fake = FakeAnthropic(tally_script)
    session = fake.sessions.add("agent_test", 2)
    fake.sessions.events.send(
        session_id=session.id,
        events=[{"type": "user.message", "content": [{"type": "text", "text": EVEN_SPLIT}]}],
    )
    turn = Conversation.open(fake.as_client(), session.id).resume()
    assert turn.reply == REPLY
    assert isinstance(turn.output, Settlement)


def test_loading_a_conversation_changes_nothing(settings: Settings) -> None:
    fake = FakeAnthropic(tally_script)
    session = fake.sessions.add("agent_test", 2)
    fake.sessions.events.send(
        session_id=session.id,
        events=[{"type": "user.message", "content": [{"type": "text", "text": EVEN_SPLIT}]}],
    )
    before = len(session.log)
    convo = Conversation.open(fake.as_client(), session.id).load()
    assert len(session.log) == before  # the pending tool call is left alone
    assert [m.role for m in convo.messages] == ["user"]


def test_a_repayment_amount_must_be_in_the_message_too(settings: Settings) -> None:
    with_repayment = copy.deepcopy(LEDGER)
    with_repayment["repayments"] = [{"from_person": "Bob", "to_person": "Alice", "amount": "15.00"}]
    fake = FakeAnthropic(lambda _: [("tool", "record_ledger", with_repayment)])
    convo = Conversation.start(fake.as_client(), settings)
    convo.send(EVEN_SPLIT)  # mentions £60, not £15
    [verdict] = verdicts(fake, convo.session_id)
    assert verdict.startswith("Rejected: 15.00 isn't in the message")


def test_a_v1_ledger_is_rejected_for_the_missing_field(settings: Settings) -> None:
    """What a V2 app says to the V1 agent: the field it has never heard of is required."""
    v1 = {k: v for k, v in LEDGER.items() if k != "repayments"}
    fake = FakeAnthropic(lambda _: [("tool", "record_ledger", v1)])
    convo = Conversation.start(fake.as_client(), settings)
    turn = convo.send(EVEN_SPLIT)
    assert verdicts(fake, convo.session_id) == ["Rejected: repayments: Field required"]
    assert turn.rejections == ["record_ledger: repayments: Field required"]
