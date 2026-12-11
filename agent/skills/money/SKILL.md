---
name: money
description: Penny-exact money splitting for shared expenses. Use whenever you split an amount between people, evenly or by shares, so the parts add up exactly to the total.
---

# money

`money.py`, in the same directory as this file, has two functions. Use them for every split; never
divide money yourself.

```python
import sys

sys.path.insert(0, "<the directory this SKILL.md is in>")
from decimal import Decimal
import money

money.split_evenly(Decimal("10.00"), 3)  # [3.34, 3.33, 3.33]
money.split_by_shares(Decimal("12.00"), [2, 2, 1, 1])  # [4.00, 4.00, 2.00, 2.00]
```

- `split_evenly(total, ways)`: `ways` penny amounts that add up exactly to `total`.
- `split_by_shares(total, shares)`: amounts in proportion to `shares` (positive integers), adding up
  exactly to `total`.
- In both, any leftover pennies go to the first amounts, in order. Pass people in the expense's
  `split_between` order so the right person gets them.
- `total` must be a `Decimal` in whole pennies and not negative. Both raise `ValueError` otherwise.
