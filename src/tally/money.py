"""Penny-exact money splitting. Standard library only, so it runs in any Python 3."""

from decimal import Decimal


def split_evenly(total: Decimal, ways: int) -> list[Decimal]:
    """Split `total` into `ways` penny amounts that add up exactly to `total`.

    Leftover pennies go to the first amounts.
    """
    if ways <= 0:
        raise ValueError("ways must be at least 1")
    return split_by_shares(total, [1] * ways)


def split_by_shares(total: Decimal, shares: list[int]) -> list[Decimal]:
    """Split `total` in proportion to `shares`, to the penny, adding up exactly to `total`.

    Leftover pennies go to the first amounts.
    """
    if not shares or any(s <= 0 for s in shares):
        raise ValueError("shares must be a non-empty list of positive integers")
    if total < 0:
        raise ValueError("cannot split a negative total")
    if total != total.quantize(Decimal("0.01")):
        raise ValueError(f"total must be whole pennies, got {total}")

    pennies = int(total * 100)
    total_shares = sum(shares)
    result = [Decimal(pennies * s // total_shares) / 100 for s in shares]
    leftover = pennies - sum(int(r * 100) for r in result)
    for i in range(leftover):
        result[i] += Decimal("0.01")
    return result
