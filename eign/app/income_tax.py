from __future__ import annotations

from decimal import Decimal

DEFAULT_INCOME_TAX_RATE = Decimal("0.13")


def net_of_income_tax(amount: Decimal, tax_rate: Decimal) -> Decimal:
    """Return an amount after withholding the income tax rate."""
    return amount * (Decimal("1") - tax_rate)
