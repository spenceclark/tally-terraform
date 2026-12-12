"""Repayments in the ledger's arithmetic, and the models' refusal of fields they don't define."""

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from tally.models import Ledger, Settlement

from .fakes import LEDGER


def ledger(*repayments: tuple[str, str, str]) -> Ledger:
    """Alice paid £60 for dinner for Alice, Bob and Cara, plus the given repayments."""
    data: dict[str, Any] = {
        **LEDGER,
        "repayments": [{"from_person": f, "to_person": t, "amount": a} for f, t, a in repayments],
    }
    return Ledger.model_validate(data)


def test_without_repayments_the_balances_are_the_expenses_alone() -> None:
    assert ledger().net_balances() == {"Alice": Decimal(40), "Bob": -20, "Cara": -20}


def test_a_repayment_raises_the_payers_balance_and_lowers_the_receivers() -> None:
    # Bob owed Alice £20 and has paid £15 of it back: he owes £5, Alice is owed £25 in all.
    assert ledger(("Bob", "Alice", "15.00")).net_balances() == {
        "Alice": Decimal(25),
        "Bob": Decimal(-5),
        "Cara": Decimal(-20),
    }


def test_a_full_repayment_leaves_that_person_even() -> None:
    balances = ledger(("Bob", "Alice", "20.00"), ("Cara", "Alice", "20.00")).net_balances()
    assert balances == {}
    # ...and an empty settlement matches it.
    assert Settlement(transfers=[], explanation="Everyone is even.").net_balances() == balances


def test_over_repaying_flips_who_owes_whom() -> None:
    assert ledger(("Bob", "Alice", "30.00")).net_balances() == {
        "Alice": Decimal(10),
        "Bob": Decimal(10),
        "Cara": Decimal(-20),
    }


def test_a_repayment_must_be_between_people_in_the_ledger() -> None:
    with pytest.raises(ValidationError, match="repayment name 'Dan' not in people"):
        ledger(("Dan", "Alice", "10.00"))


def test_nobody_repays_themselves() -> None:
    with pytest.raises(ValidationError, match="must not be the same"):
        ledger(("Alice", "Alice", "10.00"))


def test_a_ledger_from_before_repayments_is_rejected_not_guessed() -> None:
    """The V1 agent's ledger has no `repayments`. Defaulting it to [] would silently settle
    'Dan already paid Alice £20' as if he hadn't."""
    v1 = {k: v for k, v in LEDGER.items() if k != "repayments"}
    with pytest.raises(ValidationError, match="repayments"):
        Ledger.model_validate(v1)


@pytest.mark.parametrize(
    "where",
    ["ledger", "expense", "repayment"],
)
def test_unknown_fields_are_rejected_at_every_level(where: str) -> None:
    """A field this app doesn't define means the agent is on a contract it doesn't know: fail
    loudly rather than drop it."""
    data: dict[str, Any] = {
        **LEDGER,
        "expenses": [dict(e) for e in LEDGER["expenses"]],
        "repayments": [{"from_person": "Bob", "to_person": "Alice", "amount": "5.00"}],
    }
    target = {
        "ledger": data,
        "expense": data["expenses"][0],
        "repayment": data["repayments"][0],
    }[where]
    target["tip"] = "10.00"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Ledger.model_validate(data)
