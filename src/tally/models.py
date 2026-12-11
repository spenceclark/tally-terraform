"""The domain model.

These are all derived from Pydantic BaseModel
Everything else in the app passes these around: they're the extractor's output type, the
settler's input and output, and the evals' expected output. Make invalid states impossible
to build here, so the agents can't hand you rubbish.

"""

from collections import defaultdict
from decimal import Decimal
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    computed_field,
    model_validator,
)

from tally.money import split_by_shares

# Constrained types for money and names
type Money = Annotated[Decimal, Field(gt=0, decimal_places=2)]


def _unique(names: list[str]) -> list[str]:
    if len(names) != len(set(names)):
        raise ValueError("names must not repeat")
    return names


type Names = Annotated[list[str], AfterValidator(_unique)]


class NeedsClarification(BaseModel):
    """What the extractor can't fill in without asking the sender."""

    questions: list[str] = Field(
        min_length=1,
        description="Questions that need clarification from the sender. "
        "One missing or unclear thing per question",
    )


class Share(BaseModel):
    """One person's portion of an unevenly split expense."""

    person: str = Field(description="Someone in the expense's split_between")
    weight: PositiveInt = Field(description="Their portion: 2 pays twice what 1 pays")


class Expense(BaseModel):
    """Each separate cost mentioned, one entry per payment."""

    description: str = Field(description="What it was for, e.g. 'dinner' or 'taxi home'")
    amount: Money = Field(
        description="Total paid, in the ledger's currency, without the symbol, e.g. 12.50"
    )
    paid_by: str = Field(description="The payer's name exactly as written in the message")
    split_between: Names = Field(
        min_length=1,
        description="Everyone who shares this cost, including the payer if they had some",
    )
    shares: list[Share] | None = Field(
        default=None,
        description="Only when people had different amounts: one entry per person in "
        "split_between, e.g. [{'person': 'Eve', 'weight': 2}, {'person': 'Colin', 'weight': 1}] "
        "means Eve pays twice what Colin does. Leave it out for an even split.",
    )

    @model_validator(mode="after")
    def shares_match_split_between(self) -> Self:
        if self.shares is None:
            return self
        people = [share.person for share in self.shares]
        if len(people) != len(set(people)):
            raise ValueError("Each person can appear in shares only once")
        if set(people) != set(self.split_between):
            raise ValueError("Shares people must match split_between names")
        return self

    def weights(self) -> list[int]:
        """Return the list of weights corresponding to the shares, default to 1 for even split."""
        if self.shares is not None:
            by_person = {share.person: share.weight for share in self.shares}
            return [by_person[name] for name in self.split_between]
        return [1] * len(self.split_between)


class Transfer(BaseModel):
    """`from_person` pays `to_person` `amount`."""

    model_config = ConfigDict(frozen=True)  # Make Transfer instances immutable

    from_person: str = Field(description="Who sends the money. Must be one of the ledger's people")
    to_person: str = Field(description="Who receives it. Must be one of the ledger's people")
    amount: Money = Field(
        description="Amount transferred, in the ledger's currency, without the symbol, e.g. 12.50"
    )

    # Ensure that a person cannot transfer money to themselves
    @model_validator(mode="after")
    def not_paying_yourself(self) -> Self:
        if self.from_person == self.to_person:
            raise ValueError("from_person must not be the same as to_person")
        return self


class Ledger(BaseModel):
    """Everything the extractor pulled out of the user's message."""

    people: Names = Field(
        min_length=2,
        description="Everyone who paid for or shared any cost, each name once, "
        "including people who never paid",
    )
    expenses: list[Expense] = Field(
        min_length=1, description="All the expenses recorded in the ledger"
    )
    currency: str = Field(
        pattern="^[A-Z]{3}$", description="The currency used in the ledger, e.g. 'GBP'"
    )
    assumptions: list[str] = Field(
        default_factory=list,
        description="Guesses made where the message didn't say, e.g. who shared a cost. "
        "Not facts the message states.",
    )

    @computed_field
    @property
    def total(self) -> Decimal:
        """Total amount spent across all expenses"""
        return sum((expense.amount for expense in self.expenses), Decimal("0.00"))

    def net_balances(self) -> dict[str, Decimal]:
        """Calculate the net balance for each person in the ledger."""

        balances: defaultdict[str, Decimal] = defaultdict(Decimal)

        for expense in self.expenses:
            splits = split_by_shares(expense.amount, expense.weights())
            for name, share in zip(expense.split_between, splits, strict=True):
                balances[name] -= share
            balances[expense.paid_by] += expense.amount

        return {person: balance for person, balance in balances.items() if balance != 0}

    # Ensure that all people mentioned in expenses are listed in the ledger's people
    @model_validator(mode="after")
    def check_names_in_people(self) -> Self:
        all_names = set(self.people)
        for expense in self.expenses:
            if expense.paid_by not in all_names:
                raise ValueError(f"paid_by '{expense.paid_by}' not in people")
            for name in expense.split_between:
                if name not in all_names:
                    raise ValueError(f"split_between name '{name}' not in people")
        return self


class Settlement(BaseModel):
    """The final answer: who pays whom."""

    transfers: list[Transfer] = Field(description="All the transfers required to settle the ledger")

    explanation: str = Field(
        description="Short human-readable summary of the settlement. "
        "One or two plain sentences a non-technical person can follow"
    )

    def net_balances(self) -> dict[str, Decimal]:
        """Calculate the net balance for each person after all transfers."""

        balances: defaultdict[str, Decimal] = defaultdict(Decimal)

        # For each transfer, update the balances of the involved people accordingly.
        for transfer in self.transfers:
            balances[transfer.from_person] -= transfer.amount
            balances[transfer.to_person] += transfer.amount

        # Remove any people with a zero balance from the final result
        return {person: balance for person, balance in balances.items() if balance != 0}
