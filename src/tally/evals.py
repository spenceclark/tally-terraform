"""Tally's 15 eval cases, run against the agent version this release is configured for.

The first 13 are copied from the CMA build unchanged, except that the agent comes from
`Settings` (set by Terraform) instead of `claude-lock.json`. The last 2 came with repayments (V2).
In this project they are a pass/fail release check, nothing more.
"""

import asyncio
import sys
from dataclasses import dataclass
from decimal import Decimal

import anthropic
from pydantic_evals import Case, Dataset
from pydantic_evals.dataset import increment_eval_metric, set_eval_attribute
from pydantic_evals.evaluators import (
    EvaluationReason,
    Evaluator,
    EvaluatorContext,
    IsInstance,
    LLMJudge,
)

from tally.client import Conversation
from tally.models import NeedsClarification, Settlement, Transfer
from tally.settings import get_settings

JUDGE_MODEL = "anthropic:claude-haiku-5-5"  # same judge as Tally


@dataclass
class CaseMeta:
    """Per-case metadata. Shows up in reports; handy for slicing results."""

    difficulty: str  # e.g. "easy" | "medium" | "hard"


type Output = Settlement | NeedsClarification


@dataclass
class NetBalancesMatch(Evaluator[str, Output, CaseMeta]):
    """Pass if everyone ends up with the same net balance as the expected answer.

    Compare *net balances*, not the transfer list: there's often more than one valid set of
    transfers for the same outcome.
    """

    def evaluate(self, ctx: EvaluatorContext[str, Output, CaseMeta]) -> EvaluationReason:
        expected, actual = ctx.expected_output, ctx.output
        if not isinstance(expected, Settlement):
            return EvaluationReason(value=False, reason="case has no expected settlement")
        if isinstance(actual, NeedsClarification):
            return EvaluationReason(
                value=False, reason=f"asked instead of settling: {actual.questions}"
            )
        expected_balances = expected.net_balances()
        actual_balances = actual.net_balances()
        if expected_balances == actual_balances:
            return EvaluationReason(value=True)
        return EvaluationReason(
            value=False, reason=f"expected {expected_balances}, got {actual_balances}"
        )


def expected_result(*transfers: tuple[str, str, str]) -> Settlement:
    """The right answer, e.g. expected_result(("Bob", "Alice", "20.00"))."""
    return Settlement(
        transfers=[
            Transfer(from_person=f, to_person=t, amount=Decimal(a)) for f, t, a in transfers
        ],
        explanation="(expected answer)",
    )


@dataclass
class UsedSandbox(Evaluator[str, Output, CaseMeta]):
    """Pass if the agent ran code in its container. Tally read this from Logfire spans; here the
    client sees the agent's bash calls in the session's event stream."""

    def evaluate(self, ctx: EvaluatorContext[str, Output, CaseMeta]) -> bool:
        return bool(ctx.attributes.get("used_sandbox"))


# For cases where the agent should settle: the right balances, worked out in the sandbox.
SETTLES = (NetBalancesMatch(), UsedSandbox())


def build_dataset() -> Dataset[str, Output, CaseMeta]:
    """Assemble the dataset."""

    cases: list[Case[str, Output, CaseMeta]] = [
        Case(
            name="even_split",
            inputs="Alice paid £60 for dinner for Alice, Bob and Cara.",
            expected_output=expected_result(("Bob", "Alice", "20.00"), ("Cara", "Alice", "20.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="easy"),
        ),
        Case(
            name="all_square",
            inputs="Alice paid £20 for Bob's lunch and Bob paid £20 for Alice's lunch.",
            expected_output=expected_result(),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="easy"),
        ),
        Case(
            name="missing_amount",
            inputs="Bob paid for the Uber for him and Alice; Alice got dinner, £40.",
            evaluators=[IsInstance(type_name="NeedsClarification")],
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            # The second round has no price. Reusing £4.50 from the first would be a guess.
            name="missing_price",
            inputs=(
                "Alice got the first round, 3 pints at £4.50 each, for Alice, Bob and Cara. "
                "Then Bob got another round of 3 pints."
            ),
            evaluators=[IsInstance(type_name="NeedsClarification")],
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            name="payer_not_sharing",
            inputs="I'm Alice. I got the concert tickets for Bob and Cara, £45 each.",
            expected_output=expected_result(("Bob", "Alice", "45.00"), ("Cara", "Alice", "45.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            name="pennies",
            inputs="Alice paid £10 for snacks for Alice, Bob and Cara.",
            expected_output=expected_result(("Bob", "Alice", "3.33"), ("Cara", "Alice", "3.33")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            name="chain",
            inputs=(
                "Alice paid £30 for lunch for Alice and Bob. "
                "Bob paid £30 for the cinema for Bob and Cara."
            ),
            expected_output=expected_result(("Cara", "Alice", "15.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            name="readme",
            inputs=(
                "Dinner was £84, Alice paid, split between all four of us. Bob got the taxi "
                "home for him and Cara, £18. Dan bought the wine, £30, but Cara doesn't drink."
            ),
            expected_output=expected_result(
                ("Cara", "Alice", "30.00"), ("Bob", "Alice", "22.00"), ("Dan", "Alice", "1.00")
            ),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            name="weekend",
            inputs=(
                "Weekend away: Alice paid £300 for the cottage, Bob did the food shop for £90, "
                "Cara paid £30 for petrol. Split between Alice, Bob and Cara."
            ),
            expected_output=expected_result(("Cara", "Alice", "110.00"), ("Bob", "Alice", "50.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="hard"),
        ),
        Case(
            # Amounts the message never writes out: 40 x 1.80 = 72.00 and 2 x 7.50 = 15.00.
            name="road_trip",
            inputs=(
                "Alice drove: 40 litres of petrol at £1.80 a litre. Bob got lunch, £27. "
                "Cara bought 2 bottles of wine at £7.50 each. Split everything between "
                "Alice, Bob and Cara."
            ),
            expected_output=expected_result(("Cara", "Alice", "23.00"), ("Bob", "Alice", "11.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="hard"),
        ),
        Case(
            # Weighted shares: 6 shots at £2, Hattie and Eve had 2 each (shares 2, 2, 1, 1).
            name="uneven_round",
            inputs=(
                "Hattie got 6 shots for £12. Hattie and Eve had 2 each, Colin and Ben had 1 each."
            ),
            expected_output=expected_result(
                ("Eve", "Hattie", "4.00"), ("Colin", "Hattie", "2.00"), ("Ben", "Hattie", "2.00")
            ),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="hard"),
        ),
        Case(
            # Journey legs: £40 there for Dave and Cara, £40 back for all four (shares 3, 3, 1, 1).
            name="petrol_legs",
            inputs=(
                "I'm Dave. I drove us there and back and the petrol was £80. Alice and Bob got "
                "the train there and only came back with me and Cara."
            ),
            expected_output=expected_result(
                ("Cara", "Dave", "30.00"), ("Alice", "Dave", "10.00"), ("Bob", "Dave", "10.00")
            ),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="hard"),
        ),
        Case(
            name="whatsapp",
            inputs=(
                "ok so friday Dan got pizzas, 36 quid, for me him and Erin. Erin covered drinks "
                "£24.60 just her and Dan. sat I paid parking 9.00 for all 3 of us - Priya"
            ),
            expected_output=expected_result(("Priya", "Dan", "6.00"), ("Erin", "Dan", "2.70")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="hard"),
        ),
        # V2: repayments. A smoke check that the new contract works end to end, not a study of
        # how well the agent handles them.
        Case(
            name="repaid_in_part",
            inputs=(
                "Alice paid £60 for dinner for Alice, Bob and Cara. "
                "Bob has already paid Alice back £15."
            ),
            expected_output=expected_result(("Bob", "Alice", "5.00"), ("Cara", "Alice", "20.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
        Case(
            # A promise to pay isn't a repayment.
            name="repaid_and_promised",
            inputs=(
                "Dan paid £90 for the cabin for Dan, Eve and Finn. Eve has already sent Dan her "
                "£30. Finn says he'll pay Dan back next week."
            ),
            expected_output=expected_result(("Finn", "Dan", "30.00")),
            evaluators=SETTLES,
            metadata=CaseMeta(difficulty="medium"),
        ),
    ]
    return Dataset[str, Output, CaseMeta](
        name="tally",
        cases=cases,
        evaluators=[
            LLMJudge(
                rubric=(
                    "Whatever the output tells the user (an explanation, or questions to "
                    "answer) is short and a non-technical person could follow it"
                ),
                model=JUDGE_MODEL,
            ),
        ],
    )


def settle(message: str) -> Output:
    """The task: one fresh session per case."""
    convo = Conversation.start(anthropic.Anthropic(), get_settings(), title="tally eval")
    turn = convo.send(message)
    usage = convo.usage()
    set_eval_attribute("used_sandbox", turn.used_sandbox)
    set_eval_attribute("session", convo.session_id)
    set_eval_attribute("agent_version", convo.agent_version)
    increment_eval_metric("cost_usd", float(usage.priced_usd()))
    increment_eval_metric("output_tokens", usage.output_tokens)
    increment_eval_metric("running_s", usage.active_seconds)
    set_eval_attribute("rejections", len(turn.rejections))
    if turn.output is None:
        raise RuntimeError(f"no structured answer ({turn.stop_reason}): {turn.reply[:200]}")
    return turn.output


async def settle_async(message: str) -> Output:
    return await asyncio.to_thread(settle, message)


def main() -> None:
    """Run all cases. Exits non-zero if any deterministic check fails, for the release workflow."""
    report = build_dataset().evaluate_sync(settle_async, name="tally", max_concurrency=3)
    report.print(include_input=False, include_output=False, include_reasons=True)
    passed = sum(
        all(r.value is True for n, r in c.assertions.items() if n != "LLMJudge")
        for c in report.cases
    )
    cost = sum(c.metrics.get("cost_usd", 0) for c in report.cases)
    rejections = sum(c.attributes.get("rejections", 0) for c in report.cases)
    total = len(report.cases) + len(report.failures)
    print(
        f"agent v{get_settings().agent_version}; validator rejections across all cases: "
        f"{rejections}"
    )
    print(
        f"{passed}/{total} cases pass the deterministic checks; {len(report.failures)} errored; "
        f"total ${cost:.2f}"
    )
    print("PASSED" if passed == total else "FAILED")
    if passed != total:
        sys.exit(1)
