"""Tests of quantity replay with corporate actions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.holdings import CorporateActionRecord, TradeEvent, quantity_on

JAN = date(2024, 1, 10)
SPLIT = date(2024, 8, 20)
OCT = date(2024, 10, 14)


def test_quantity_applies_split_before_same_day_trades() -> None:
    events = [
        TradeEvent(JAN, Decimal(220)),
        TradeEvent(SPLIT, Decimal(10)),
        TradeEvent(OCT, Decimal(-220)),
    ]
    actions = [CorporateActionRecord(SPLIT, Decimal(1), Decimal(8))]

    assert quantity_on(events, actions, date(2024, 8, 19)) == Decimal(220)
    assert quantity_on(events, actions, SPLIT) == Decimal(220 * 8 + 10)
    assert quantity_on(events, actions, OCT) == Decimal(220 * 8 + 10 - 220)
