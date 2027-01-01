from __future__ import annotations

from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..database import get_frontend_db
from ..models import Asset as AssetModel
from ..models import AssetClass as AssetClassModel
from ..models import Trade as TradeModel
from ..models import User as UserModel
from ..schemas import (
    Asset,
    AssetCreate,
    AssetPage,
    AssetSortField,
    AssetUnit,
    AssetUpdate,
    MetalForm,
    SortDirection,
)
from ..trading import is_cash_asset, recalculate_position

router = APIRouter(prefix="/assets", tags=["assets"])

METAL_CLASS_CODE = "METAL"
METAL_FORM_BULLION = "BULLION"
METAL_FORM_COIN = "COIN"
METAL_FORM_PAPER = "PAPER"
METAL_FORM_UNITS = {
    METAL_FORM_BULLION: "g",
    METAL_FORM_COIN: "coin",
    METAL_FORM_PAPER: "g",
}
METAL_CURRENCY = "RUB"


def to_api_asset(asset: AssetModel) -> Asset:
    """Convert the ORM position into the API representation."""
    return Asset(
        id=asset.id,
        assetClassId=asset.asset_class_id,
        assetClassCode=asset.asset_class.code,
        name=asset.name,
        ticker=asset.ticker,
        isin=asset.isin,
        metalCode=asset.metal_code,
        metalForm=cast(MetalForm | None, asset.metal_form),
        coinWeight=float(asset.coin_weight) if asset.coin_weight is not None else None,
        currency=asset.currency,
        quantity=float(asset.quantity),
        unit=cast(AssetUnit, asset.unit),
        avgPurchasePrice=(
            float(asset.avg_purchase_price) if asset.avg_purchase_price is not None else None
        ),
        currentPrice=float(asset.current_price) if asset.current_price is not None else None,
        custodian=asset.custodian,
        createdAt=asset.created_at,
        updatedAt=asset.updated_at,
    )


def get_owned_asset(session: Session, owner_id: int, asset_id: int) -> AssetModel:
    """Return the position of the current user or raise 404."""
    asset = session.execute(
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(AssetModel.id == asset_id, AssetModel.owner_id == owner_id)
    ).scalar_one_or_none()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found"
        )
    return asset


def _get_asset_class(session: Session, asset_class_id: int) -> AssetClassModel:
    asset_class = session.get(AssetClassModel, asset_class_id)
    if asset_class is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Asset class {asset_class_id} does not exist",
        )
    return asset_class


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _validate_asset_attributes(
    asset_class: AssetClassModel,
    *,
    metal_code: str | None,
    metal_form: str | None,
    coin_weight: Decimal | None,
    ticker: str | None,
    isin: str | None,
    unit: str,
    currency: str,
) -> None:
    """Validate fields that depend on the asset class."""
    if asset_class.code == METAL_CLASS_CODE:
        if not metal_code:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="metal_code is required for the METAL asset class",
            )
        if not metal_form:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="metalForm is required for the METAL asset class",
            )
        if isin:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="isin is not allowed for the METAL asset class",
            )
        if metal_form == METAL_FORM_PAPER:
            if not ticker:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="ticker is required for PAPER metal positions",
                )
        elif ticker:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="ticker is only allowed for PAPER metal positions",
            )
        if metal_form == METAL_FORM_COIN:
            if coin_weight is None or coin_weight <= 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="coinWeight > 0 is required for COIN metal positions",
                )
        elif coin_weight is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="coinWeight is only allowed for COIN metal positions",
            )
        expected_unit = METAL_FORM_UNITS[metal_form]
        if unit != expected_unit:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"unit must be '{expected_unit}' for {metal_form} metal positions",
            )
        if currency != METAL_CURRENCY:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="currency must be RUB for METAL positions",
            )
        return

    if metal_code:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="metal_code is only allowed for the METAL asset class",
        )
    if metal_form:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="metalForm is only allowed for the METAL asset class",
        )
    if coin_weight is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="coinWeight is only allowed for COIN metal positions",
        )
    if unit == "coin":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="unit 'coin' is only allowed for COIN metal positions",
        )


def _has_trades(session: Session, asset_id: int) -> bool:
    return (
        session.execute(select(TradeModel.id).where(TradeModel.asset_id == asset_id).limit(1)).first()
        is not None
    )


def _ensure_unique_asset(
    session: Session,
    owner_id: int,
    name: str,
    custodian: str | None,
    exclude_asset_id: int | None = None,
) -> None:
    stmt = select(AssetModel.id).where(
        AssetModel.owner_id == owner_id, AssetModel.name == name
    )
    stmt = stmt.where(
        AssetModel.custodian.is_(None)
        if custodian is None
        else AssetModel.custodian == custodian
    )
    if exclude_asset_id is not None:
        stmt = stmt.where(AssetModel.id != exclude_asset_id)
    if session.execute(stmt.limit(1)).first() is not None:
        detail = (
            f"Asset '{name}' already exists"
            if custodian is None
            else f"Asset '{name}' with custodian '{custodian}' already exists"
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


@router.get("", response_model=list[Asset] | AssetPage, summary="List positions")
def list_assets(
    assetClassId: int | None = None,
    search: str | None = Query(default=None, max_length=200),
    excludeZero: bool = False,
    sortBy: AssetSortField | None = None,
    sortDir: SortDirection = "asc",
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> list[Asset] | AssetPage:
    """Return the current user's positions with optional filtering, sorting and paging."""
    conditions = [AssetModel.owner_id == user.id]
    if assetClassId is not None:
        conditions.append(AssetModel.asset_class_id == assetClassId)
    if excludeZero:
        conditions.append(AssetModel.quantity > 0)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(
                AssetModel.name.ilike(pattern),
                AssetModel.ticker.ilike(pattern),
                AssetModel.isin.ilike(pattern),
                AssetModel.custodian.ilike(pattern),
                AssetModel.asset_class.has(AssetClassModel.code.ilike(pattern)),
            )
        )

    stmt = (
        select(AssetModel)
        .options(joinedload(AssetModel.asset_class))
        .where(*conditions)
    )
    if sortBy is None:
        stmt = stmt.order_by(AssetModel.id)
    else:
        if sortBy == "assetClassCode":
            stmt = stmt.join(AssetModel.asset_class)
            order_column = func.lower(AssetClassModel.code)
        elif sortBy == "name":
            order_column = func.lower(AssetModel.name)
        else:
            order_column = AssetModel.quantity
        if sortDir == "desc":
            stmt = stmt.order_by(order_column.desc(), AssetModel.id.desc())
        else:
            stmt = stmt.order_by(order_column.asc(), AssetModel.id.asc())

    if limit is not None:
        total = session.execute(
            select(func.count()).select_from(AssetModel).where(*conditions)
        ).scalar_one()
        assets = session.execute(stmt.limit(limit).offset(offset)).scalars().all()
        return AssetPage(
            items=[to_api_asset(asset) for asset in assets],
            total=total,
            limit=limit,
            offset=offset,
        )

    if offset:
        stmt = stmt.offset(offset)
    assets = session.execute(stmt).scalars().all()
    return [to_api_asset(asset) for asset in assets]


@router.get("/{assetId}", response_model=Asset, summary="Get a position")
def get_asset(
    assetId: int,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Asset:
    """Return one of the current user's positions."""
    return to_api_asset(get_owned_asset(session, user.id, assetId))


@router.post("", response_model=Asset, status_code=status.HTTP_201_CREATED, summary="Create a position")
def create_asset(
    payload: AssetCreate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Asset:
    """Create a position. Its quantity may be set manually while it has no trades."""
    asset_class = _get_asset_class(session, payload.assetClassId)
    metal_code = _clean_text(payload.metalCode)
    if metal_code:
        metal_code = metal_code.upper()
    ticker = _clean_text(payload.ticker)
    isin = _clean_text(payload.isin)
    coin_weight = (
        Decimal(str(payload.coinWeight)) if payload.coinWeight is not None else None
    )
    _validate_asset_attributes(
        asset_class,
        metal_code=metal_code,
        metal_form=payload.metalForm,
        coin_weight=coin_weight,
        ticker=ticker,
        isin=isin,
        unit=payload.unit,
        currency=payload.currency,
    )
    _ensure_unique_asset(session, user.id, payload.name, payload.custodian)

    asset = AssetModel(
        owner_id=user.id,
        asset_class=asset_class,
        name=payload.name,
        ticker=ticker,
        isin=isin,
        metal_code=metal_code,
        metal_form=payload.metalForm,
        coin_weight=coin_weight,
        currency=payload.currency,
        quantity=Decimal(str(payload.quantity)),
        unit=payload.unit,
        avg_purchase_price=(
            Decimal(str(payload.avgPurchasePrice))
            if payload.avgPurchasePrice is not None
            else None
        ),
        current_price=(
            Decimal(str(payload.currentPrice)) if payload.currentPrice is not None else None
        ),
        custodian=payload.custodian,
    )
    session.add(asset)
    session.commit()
    session.refresh(asset)
    return to_api_asset(asset)


@router.patch("/{assetId}", response_model=Asset, summary="Update a position")
def update_asset(
    assetId: int,
    payload: AssetUpdate,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> Asset:
    """Update a position.

    Quantity and average purchase price are derived from trades, so they can
    only be changed while the position has no trades.
    """
    asset = get_owned_asset(session, user.id, assetId)
    data = payload.model_dump(exclude_unset=True)

    derived_fields = {"quantity", "avgPurchasePrice"} & data.keys()
    if derived_fields and _has_trades(session, asset.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Quantity and average purchase price are derived from trades",
        )

    if "name" in data or "custodian" in data:
        name = data["name"] if data.get("name") is not None else asset.name
        custodian = data["custodian"] if "custodian" in data else asset.custodian
        _ensure_unique_asset(
            session, user.id, name, custodian, exclude_asset_id=asset.id
        )

    # Required fields: an explicit null is ignored, like an omitted field.
    if data.get("name") is not None:
        asset.name = data["name"]

    asset_class = asset.asset_class
    class_changed = data.get("assetClassId") is not None
    if class_changed:
        asset_class = _get_asset_class(session, data["assetClassId"])

    ticker = data["ticker"] if "ticker" in data else asset.ticker
    if ticker is not None:
        ticker = _clean_text(ticker)
    isin = data["isin"] if "isin" in data else asset.isin
    if isin is not None:
        isin = _clean_text(isin)
    unit = data["unit"] if data.get("unit") is not None else asset.unit
    currency = data["currency"] if data.get("currency") is not None else asset.currency

    if asset_class.code == METAL_CLASS_CODE:
        metal_code = asset.metal_code
        if data.get("metalCode") is not None:
            metal_code = _clean_text(data["metalCode"])
            if metal_code:
                metal_code = metal_code.upper()
        metal_form = (
            data["metalForm"]
            if data.get("metalForm") is not None
            else asset.metal_form
        )
        if metal_form == METAL_FORM_COIN:
            if "coinWeight" in data:
                raw_weight = data["coinWeight"]
                coin_weight = (
                    Decimal(str(raw_weight)) if raw_weight is not None else None
                )
            else:
                coin_weight = asset.coin_weight
        else:
            raw_weight = data.get("coinWeight")
            coin_weight = (
                Decimal(str(raw_weight)) if raw_weight is not None else None
            )
        _validate_asset_attributes(
            asset_class,
            metal_code=metal_code,
            metal_form=metal_form,
            coin_weight=coin_weight,
            ticker=ticker,
            isin=isin,
            unit=unit,
            currency=currency,
        )
        asset.metal_code = metal_code
        asset.metal_form = metal_form
        asset.coin_weight = coin_weight
    else:
        if (
            data.get("metalCode") is not None
            or data.get("metalForm") is not None
            or data.get("coinWeight") is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="metal fields are only allowed for the METAL asset class",
            )
        _validate_asset_attributes(
            asset_class,
            metal_code=None,
            metal_form=None,
            coin_weight=None,
            ticker=ticker,
            isin=isin,
            unit=unit,
            currency=currency,
        )
        asset.metal_code = None
        asset.metal_form = None
        asset.coin_weight = None

    if class_changed:
        asset.asset_class = asset_class
    if data.get("unit") is not None:
        asset.unit = data["unit"]
    if data.get("currency") is not None:
        asset.currency = data["currency"]
    if data.get("quantity") is not None:
        asset.quantity = Decimal(str(data["quantity"]))

    # Nullable fields: an explicit null clears the value.
    if "ticker" in data:
        asset.ticker = _clean_text(data["ticker"])
    if "isin" in data:
        asset.isin = _clean_text(data["isin"])
    if "custodian" in data:
        asset.custodian = data["custodian"]
    if "avgPurchasePrice" in data:
        value = data["avgPurchasePrice"]
        asset.avg_purchase_price = Decimal(str(value)) if value is not None else None
    if "currentPrice" in data:
        value = data["currentPrice"]
        asset.current_price = Decimal(str(value)) if value is not None else None

    session.commit()
    session.refresh(asset)
    return to_api_asset(asset)


@router.delete("/{assetId}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a position")
def delete_asset(
    assetId: int,
    user: UserModel = Depends(get_current_user),
    session: Session = Depends(get_frontend_db),
) -> None:
    """Delete a position together with its trade history (database cascade)."""
    asset = get_owned_asset(session, user.id, assetId)
    linked_cash_assets: dict[int, AssetModel] = {}
    if not is_cash_asset(asset):
        trade_ids = select(TradeModel.id).where(TradeModel.asset_id == asset.id)
        cash_ids = select(TradeModel.asset_id).where(
            TradeModel.linked_trade_id.in_(trade_ids)
        )
        for cash_asset in session.execute(
            select(AssetModel).where(AssetModel.id.in_(cash_ids))
        ).scalars().all():
            linked_cash_assets[cash_asset.id] = cash_asset
    session.delete(asset)
    session.flush()
    for cash_asset in linked_cash_assets.values():
        recalculate_position(session, cash_asset)
        cash_asset.current_price = Decimal("1")
    session.commit()
