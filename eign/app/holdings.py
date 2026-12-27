from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import CorporateAction as CorporateActionModel


@dataclass(frozen=True)
class CorporateActionRecord:
    """A split or consolidation of an asset."""

    effective_date: date
    ratio_from: Decimal
    ratio_to: Decimal

    @property
    def factor(self) -> Decimal:
        return self.ratio_to / self.ratio_from


@dataclass(frozen=True)
class TradeEvent:
    """A quantity-changing event of a portfolio position."""

    trade_date: date
    delta: Decimal


def load_corporate_actions(
    session: Session, asset_ids: Iterable[int]
) -> dict[int, list[CorporateActionRecord]]:
    """Load corporate actions of the given assets, ordered by effective date."""
    ids = list(asset_ids)
    if not ids:
        return {}
    rows = session.execute(
        select(CorporateActionModel)
        .where(CorporateActionModel.asset_id.in_(ids))
        .order_by(
            CorporateActionModel.asset_id,
            CorporateActionModel.effective_date,
            CorporateActionModel.id,
        )
    ).scalars().all()
    actions: dict[int, list[CorporateActionRecord]] = {}
    for row in rows:
        actions.setdefault(row.asset_id, []).append(
            CorporateActionRecord(
                effective_date=row.effective_date,
                ratio_from=row.ratio_from,
                ratio_to=row.ratio_to,
            )
        )
    return actions


def quantity_on(
    events: Sequence[TradeEvent],
    actions: Sequence[CorporateActionRecord],
    day: date,
) -> Decimal:
    """Replay trades and corporate actions up to `day` inclusive.

    A corporate action is applied before trades of the same date, because a
    split changes the meaning of quantities traded on its effective date.
    """
    quantity = Decimal(0)
    event_index = 0
    action_index = 0
    while True:
        event = (
            events[event_index]
            if event_index < len(events) and events[event_index].trade_date <= day
            else None
        )
        action = (
            actions[action_index]
            if action_index < len(actions)
            and actions[action_index].effective_date <= day
            else None
        )
        if action is not None and (
            event is None or action.effective_date <= event.trade_date
        ):
            quantity *= action.factor
            action_index += 1
            continue
        if event is not None:
            quantity += event.delta
            event_index += 1
            continue
        return quantity
