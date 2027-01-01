from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

UserRole = Literal["admin", "user"]
TradeType = Literal["BUY", "SELL"]
TradeRole = Literal[
    "TRADE",
    "OPENING_BALANCE",
    "REDEMPTION",
    "TRANSFER",
    "CONVERSION",
    "SPLIT_CREDIT",
    "TAX_REBALANCE",
    "DEPOSIT",
    "WITHDRAWAL",
    "TRADE_SETTLEMENT",
    "INCOME_SETTLEMENT",
    "CASH_FEE",
    "CASH_TAX",
    "CASH_CONVERSION",
    "CASH_TRANSFER",
    "CASH_ADJUSTMENT",
]
PlanStatus = Literal["planned", "executed", "cancelled"]
PlanStatusInput = Literal["planned", "cancelled"]
AssetUnit = str
MetalForm = Literal["BULLION", "COIN", "PAPER"]
PriceInstrumentType = Literal["ticker", "isin", "metal", "currency"]
IncomeType = Literal["dividend", "coupon", "interest", "other"]
SortDirection = Literal["asc", "desc"]
AssetSortField = Literal["name", "assetClassCode", "quantity"]
TradeSortField = Literal["tradeDate", "tradeType", "quantity", "price", "fee"]
IncomeSortField = Literal["month", "incomeType"]

CURRENCY_PATTERN = r"^[A-Z]{3}$"


class Error(BaseModel):
    """Standard error response."""

    message: str


class HealthStatus(BaseModel):
    """Service liveness response."""

    status: str


class User(BaseModel):
    """A portfolio owner as exposed by the API."""

    id: int = Field(description="Database identifier.")
    login: str = Field(description="Login taken from the client certificate CN.")
    role: UserRole = Field(description="Application role.")
    isActive: bool = Field(description="Whether the user may sign in.")
    baseCurrency: str = Field(description="Base currency of the user's portfolio.")
    riskFreeRate: float | None = Field(
        default=None,
        description=(
            "Annual risk-free rate used by Sharpe/Sortino, or null to use the "
            "service default."
        ),
    )
    incomeTaxRate: float = Field(
        description="Income tax rate applied to planned income (0.13 = 13 %)."
    )
    lastLoginAt: datetime | None = Field(
        default=None, description="Last successful sign-in, or null."
    )


class UserSettingsUpdate(BaseModel):
    """Payload for changing the caller's own portfolio settings."""

    baseCurrency: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z]{3}$",
        description="New base currency of the portfolio (fiat or metal code).",
    )
    riskFreeRate: float | None = Field(
        default=None,
        ge=-1.0,
        le=10.0,
        description="Annual risk-free rate; null restores the service default.",
    )
    incomeTaxRate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Income tax rate; null restores the default 13%.",
    )


class UserCreate(BaseModel):
    """Payload for creating a user (administrators only)."""

    login: str = Field(
        min_length=1,
        max_length=128,
        description="Login that must match the CN of the user's certificate.",
    )
    role: UserRole = Field(default="user", description="Initial application role.")


class UserUpdate(BaseModel):
    """Payload for partially updating a user (administrators only)."""

    role: UserRole | None = Field(default=None, description="New application role.")
    isActive: bool | None = Field(
        default=None, description="Set to false to deactivate the user."
    )


class Asset(BaseModel):
    """A portfolio position."""

    id: int = Field(description="Database identifier.")
    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code (EQUITY, BOND, ...).")
    name: str = Field(description="Position name.")
    ticker: str | None = Field(default=None, description="Exchange ticker.")
    isin: str | None = Field(default=None, description="ISIN code.")
    metalCode: str | None = Field(default=None, description="Metal code for METAL positions (XAU, XAG, ...).")
    metalForm: MetalForm | None = Field(
        default=None,
        description="Form of a METAL position: BULLION, COIN or PAPER.",
    )
    coinWeight: float | None = Field(
        default=None,
        description="Weight of one coin in grams; required for COIN metal positions.",
    )
    currency: str = Field(description="Currency of the position.")
    quantity: float = Field(description="Units held; derived from trades.")
    unit: AssetUnit = Field(description="Unit of the quantity.")
    avgPurchasePrice: float | None = Field(
        default=None, description="Weighted average cost per unit, or null."
    )
    currentPrice: float | None = Field(
        default=None, description="Last known price per unit, or null."
    )
    custodian: str | None = Field(default=None, description="Broker or storage.")
    createdAt: datetime = Field(description="Creation timestamp.")
    updatedAt: datetime = Field(description="Last modification timestamp.")


class AssetPage(BaseModel):
    """A page of positions."""

    items: list[Asset] = Field(description="Positions on this page.")
    total: int = Field(description="Total positions matching the filters.")
    limit: int = Field(description="Requested page size.")
    offset: int = Field(description="Offset of the first item in the result set.")


class AssetCreate(BaseModel):
    """Payload for creating a position."""

    assetClassId: int = Field(description="Asset class identifier.")
    name: str = Field(min_length=1, max_length=255, description="Position name.")
    unit: AssetUnit = Field(description="Unit of the quantity.")
    quantity: float = Field(default=0, ge=0, description="Initial quantity.")
    ticker: str | None = Field(default=None, max_length=32, description="Exchange ticker.")
    isin: str | None = Field(default=None, max_length=12, description="ISIN code.")
    metalCode: str | None = Field(
        default=None, max_length=8, description="Metal code; required for METAL."
    )
    metalForm: MetalForm | None = Field(
        default=None,
        description="Metal form; required for METAL.",
    )
    coinWeight: float | None = Field(
        default=None,
        gt=0,
        description="Weight of one coin in grams; required for COIN metal positions.",
    )
    currency: str = Field(default="RUB", pattern=CURRENCY_PATTERN, description="Currency.")
    avgPurchasePrice: float | None = Field(
        default=None, ge=0, description="Average purchase price per unit."
    )
    currentPrice: float | None = Field(
        default=None, ge=0, description="Current price per unit."
    )
    custodian: str | None = Field(default=None, max_length=128, description="Broker or storage.")


class AssetUpdate(BaseModel):
    """Payload for partially updating a position."""

    assetClassId: int | None = Field(default=None, description="Asset class identifier.")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    unit: AssetUnit | None = None
    quantity: float | None = Field(
        default=None, ge=0, description="Only for positions without trades."
    )
    ticker: str | None = Field(default=None, max_length=32)
    isin: str | None = Field(default=None, max_length=12)
    metalCode: str | None = Field(default=None, max_length=8)
    metalForm: MetalForm | None = None
    coinWeight: float | None = Field(
        default=None,
        gt=0,
        description="Weight of one coin in grams; required for COIN metal positions.",
    )
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    avgPurchasePrice: float | None = Field(
        default=None, ge=0, description="Only for positions without trades."
    )
    currentPrice: float | None = Field(default=None, ge=0)
    custodian: str | None = Field(default=None, max_length=128)


class Trade(BaseModel):
    """A registered buy or sell transaction."""

    id: int = Field(description="Database identifier.")
    assetId: int = Field(description="Position the trade belongs to.")
    tradeType: TradeType = Field(description="BUY or SELL.")
    tradeDate: date = Field(description="Trade date.")
    quantity: float = Field(description="Traded quantity.")
    price: float = Field(description="Price per unit.")
    amount: float = Field(
        description=(
            "Total trade amount (quantity × price); for CASH positions this is "
            "the deposited or withdrawn sum."
        )
    )
    fee: float = Field(description="Commission paid.")
    currency: str = Field(description="Trade currency.")
    tradeRole: TradeRole = Field(description="Role of the trade or cash movement.")
    affectsCashFlow: bool = Field(
        description="Whether the trade is an external cash flow for TWR/XIRR."
    )
    linkedTradeId: int | None = Field(
        default=None, description="Source security trade for a cash settlement row."
    )
    linkedIncomeId: int | None = Field(
        default=None, description="Income row credited by a cash settlement row."
    )
    note: str | None = Field(default=None, description="Free-form note.")
    createdAt: datetime = Field(description="Creation timestamp.")


class TradePage(BaseModel):
    """A page of trades."""

    items: list[Trade] = Field(description="Trades on this page.")
    total: int = Field(description="Total trades matching the filters.")
    limit: int = Field(description="Requested page size.")
    offset: int = Field(description="Offset of the first item in the result set.")


class TradeCreate(BaseModel):
    """Payload for registering a trade.

    Cash positions use `amount` only: a BUY deposits money and a SELL withdraws
    it. Other positions use `quantity` and `price`.
    """

    assetId: int = Field(description="Position the trade belongs to.")
    tradeType: TradeType = Field(description="BUY or SELL.")
    tradeDate: date = Field(description="Trade date.")
    quantity: float | None = Field(
        default=None, gt=0, description="Traded quantity; required for non-CASH positions."
    )
    price: float | None = Field(
        default=None, ge=0, description="Price per unit; required for non-CASH positions."
    )
    amount: float | None = Field(
        default=None,
        gt=0,
        description="Deposited or withdrawn sum; required for CASH positions only.",
    )
    fee: float = Field(
        default=0,
        ge=0,
        description="Commission paid (always zero for CASH positions).",
    )
    currency: str | None = Field(
        default=None,
        pattern=CURRENCY_PATTERN,
        description="Defaults to the position currency; a different one is rejected.",
    )
    tradeRole: TradeRole | None = Field(
        default=None,
        description=(
            "Role of the trade. Non-CASH trades default to TRADE; CASH trades "
            "default to DEPOSIT (BUY) or WITHDRAWAL (SELL)."
        ),
    )
    settlementAssetId: int | None = Field(
        default=None,
        description=(
            "CASH position used to settle a security trade. When omitted, the "
            "only CASH position with the same custodian and currency is used."
        ),
    )
    createCashSettlement: bool = Field(
        default=True,
        description=(
            "Create the linked CASH settlement for security trades. Set to false "
            "only when cash movements are imported separately."
        ),
    )
    linkedTradeId: int | None = Field(
        default=None,
        description="Source security trade for a manually created cash row.",
    )
    linkedIncomeId: int | None = Field(
        default=None,
        description="Income row credited by a manually created cash row.",
    )
    note: str | None = Field(default=None, max_length=512)


class TradeUpdate(BaseModel):
    """Payload for correcting a trade; the position is recalculated."""

    tradeType: TradeType | None = None
    tradeDate: date | None = None
    quantity: float | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, ge=0)
    amount: float | None = Field(
        default=None, gt=0, description="Deposited or withdrawn sum; CASH positions only."
    )
    fee: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    tradeRole: TradeRole | None = Field(
        default=None, description="New role; affects_cash_flow is derived from it."
    )
    note: str | None = Field(default=None, max_length=512)


class AssetClassInfo(BaseModel):
    """An entry of the asset class dictionary."""

    id: int = Field(description="Database identifier.")
    code: str = Field(description="Stable code (EQUITY, BOND, REIT, CASH, METAL).")
    name: str = Field(description="Human-readable name.")
    sortOrder: int = Field(description="Display order.")


class TradePlan(BaseModel):
    """A planned purchase or sale for a month."""

    id: int = Field(description="Database identifier.")
    assetId: int | None = Field(default=None, description="Target position, if planned per asset.")
    assetClassId: int | None = Field(default=None, description="Target class, if planned per class.")
    month: date = Field(description="Target month (always the first day of the month).")
    direction: TradeType = Field(description="BUY or SELL.")
    amount: float | None = Field(
        default=None, description="Planned amount in the position currency."
    )
    quantity: float | None = Field(
        default=None,
        description="Planned quantity in units; only for plans attached to a position.",
    )
    filled: float = Field(
        description=(
            "Progress of the month in the same unit as the target: traded units "
            "when `quantity` is set, otherwise the traded amount of the month."
        )
    )
    status: PlanStatus = Field(
        description="planned, executed (reached by the trades of the month) or cancelled."
    )
    note: str | None = Field(default=None, description="Free-form note.")
    createdAt: datetime = Field(description="Creation timestamp.")


class TradePlanCreate(BaseModel):
    """Payload for planning a trade."""

    month: date = Field(description="Target month; normalised to the first day.")
    direction: TradeType = Field(description="BUY or SELL.")
    amount: float | None = Field(
        default=None, gt=0, description="Planned amount; exactly one of amount/quantity."
    )
    quantity: float | None = Field(
        default=None, gt=0, description="Planned quantity; requires assetId."
    )
    assetId: int | None = Field(default=None, description="Target position.")
    assetClassId: int | None = Field(default=None, description="Target class.")
    note: str | None = Field(default=None, max_length=512)


class TradePlanUpdate(BaseModel):
    """Payload for changing a planned trade."""

    month: date | None = Field(default=None, description="Target month; normalised to the first day.")
    direction: TradeType | None = None
    amount: float | None = Field(default=None, gt=0)
    quantity: float | None = Field(
        default=None, gt=0, description="Planned quantity; null clears it."
    )
    assetId: int | None = Field(
        default=None, description="Target position; null clears it."
    )
    assetClassId: int | None = Field(
        default=None, description="Target class; null clears it."
    )
    status: PlanStatusInput | None = None
    note: str | None = Field(default=None, max_length=512)


class IncomePlan(BaseModel):
    """A planned income payment for a month."""

    id: int = Field(description="Database identifier.")
    assetId: int = Field(description="Income source position.")
    month: date = Field(description="Target month (always the first day of the month).")
    incomeType: IncomeType = Field(description="dividend, coupon, interest or other.")
    currency: str = Field(description="Currency of the planned amount.")
    amountPerUnit: float = Field(description="Planned income per one unit of the position.")
    taxRate: float = Field(description="Income tax rate applied to this plan (0.13 = 13 %).")
    quantity: float = Field(description="Current quantity of the position used for the total.")
    plannedGross: float = Field(description="Planned income total before tax.")
    plannedNet: float = Field(description="Planned income total after income tax.")
    filled: float = Field(
        description=(
            "Actual income of the same position, month, type and currency "
            "recorded in the income table."
        )
    )
    status: PlanStatus = Field(
        description="planned, executed (actual income reached the net target) or cancelled."
    )
    note: str | None = Field(default=None, description="Free-form note.")
    createdAt: datetime = Field(description="Creation timestamp.")


class IncomePlanCreate(BaseModel):
    """Payload for planning income."""

    month: date = Field(description="Target month; normalised to the first day.")
    incomeType: IncomeType = Field(description="dividend, coupon, interest or other.")
    assetId: int = Field(description="Income source position.")
    currency: str | None = Field(
        default=None,
        pattern=CURRENCY_PATTERN,
        description="Defaults to the position currency.",
    )
    amountPerUnit: float = Field(gt=0, description="Planned income per one unit.")
    taxRate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Income tax rate; defaults to the user's setting.",
    )
    note: str | None = Field(default=None, max_length=512)


class IncomePlanUpdate(BaseModel):
    """Payload for changing a planned income payment."""

    month: date | None = Field(default=None, description="Target month; normalised to the first day.")
    incomeType: IncomeType | None = None
    assetId: int | None = Field(default=None, description="Income source position.")
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    amountPerUnit: float | None = Field(default=None, gt=0)
    taxRate: float | None = Field(default=None, ge=0.0, le=1.0)
    status: PlanStatusInput | None = None
    note: str | None = Field(default=None, max_length=512)


class GoalAllocation(BaseModel):
    """Target weight of one asset class in the portfolio."""

    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code.")
    targetWeight: float = Field(description="Target share of the portfolio (0..1).")


class Goal(BaseModel):
    """Portfolio goals of the current user."""

    id: int | None = Field(default=None, description="Database identifier; null until saved.")
    currency: str = Field(
        description="Currency of the target value: fiat code or metal code (XAU/XAG, per gram)."
    )
    targetTotalValue: float | None = Field(default=None, description="Target portfolio value.")
    targetAnnualReturn: float | None = Field(
        default=None, description="Target annual return (0.1 = 10 %)."
    )
    allocations: list[GoalAllocation] = Field(
        default_factory=list[GoalAllocation], description="Target weights by asset class."
    )
    updatedAt: datetime | None = Field(default=None, description="Last update timestamp.")


class GoalAllocationInput(BaseModel):
    """Target weight of one asset class in a goal payload."""

    assetClassId: int = Field(description="Asset class identifier.")
    targetWeight: float = Field(ge=0, le=1, description="Target share of the portfolio.")


class GoalUpdate(BaseModel):
    """Payload for saving portfolio goals; allocations are replaced entirely."""

    currency: str = Field(
        default="RUB",
        pattern=r"^[A-Za-z]{3}$",
        description="Currency of the target value (RUB/USD/… or XAU/XAG per gram).",
    )
    targetTotalValue: float | None = Field(default=None, gt=0)
    targetAnnualReturn: float | None = Field(default=None, ge=-1.0, le=10.0)
    allocations: list[GoalAllocationInput] = Field(default_factory=list[GoalAllocationInput])


class GoalAllocationProgress(BaseModel):
    """Comparison of the target and actual weight of an asset class."""

    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code.")
    targetWeight: float = Field(description="Target share (0..1).")
    actualWeight: float = Field(description="Actual share (0..1).")
    delta: float = Field(description="actualWeight - targetWeight.")


class GoalProgress(BaseModel):
    """How far the portfolio is from its goals."""

    currency: str = Field(description="Currency the target value is expressed in.")
    baseCurrency: str = Field(description="Base currency of the portfolio.")
    asOf: date = Field(description="Valuation date.")
    targetTotalValue: float | None = Field(default=None, description="Target value as set.")
    targetTotalValueBase: float | None = Field(
        default=None, description="Target value converted to the base currency."
    )
    currentValueBase: float = Field(description="Current portfolio value in the base currency.")
    valueProgress: float | None = Field(
        default=None, description="currentValueBase / targetTotalValueBase, or null."
    )
    valueGapBase: float | None = Field(
        default=None, description="Remaining amount in the base currency (negative when exceeded)."
    )
    targetAnnualReturn: float | None = Field(default=None, description="Target annual return.")
    actualAnnualReturn: float | None = Field(
        default=None, description="Actual annualised TWR, or null without history."
    )
    returnGap: float | None = Field(
        default=None, description="actualAnnualReturn - targetAnnualReturn."
    )
    allocations: list[GoalAllocationProgress] = Field(
        default_factory=list[GoalAllocationProgress],
        description="Target vs actual weights.",
    )


class Price(BaseModel):
    """A cached market price or currency rate."""

    id: int = Field(description="Database identifier.")
    instrument: str = Field(description="Ticker, ISIN, metal or currency code.")
    instrumentType: PriceInstrumentType = Field(description="Kind of the instrument.")
    source: str = Field(description="Quote source (manual, moex, cbr, guldvegt).")
    priceDate: date = Field(description="Quote date.")
    price: float = Field(description="Price per unit in `currency`.")
    currency: str = Field(description="Quote currency.")


class PriceCreate(BaseModel):
    """Payload for entering a quote manually."""

    instrument: str = Field(min_length=1, max_length=32, description="Ticker, ISIN or metal code.")
    instrumentType: PriceInstrumentType = Field(description="Kind of the instrument.")
    price: float = Field(gt=0, description="Price per unit.")
    currency: str = Field(default="RUB", pattern=CURRENCY_PATTERN)
    priceDate: date | None = Field(
        default=None, description="Quote date; defaults to today."
    )


class PriceRefreshResult(BaseModel):
    """Result of refreshing MOEX quotes for the user's open positions."""

    asOf: date = Field(description="Date of the fetched quotes.")
    instruments: int = Field(description="Instruments with ticker or ISIN.")
    stored: int = Field(description="Quotes stored or updated.")
    skippedManual: int = Field(
        description="Instruments skipped because a manual quote exists for the date."
    )
    failed: int = Field(description="Instruments whose quote could not be fetched.")


class PortfolioPosition(BaseModel):
    """A position valued at the latest known price."""

    assetIds: list[int] = Field(
        description="Database identifiers of the merged positions."
    )
    name: str = Field(description="Position name.")
    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code.")
    currency: str = Field(description="Position currency.")
    quantity: float = Field(description="Units held across the merged positions.")
    avgPurchasePrice: float | None = Field(
        default=None, description="Weighted average purchase price per unit, or null."
    )
    price: float | None = Field(default=None, description="Price per unit used for valuation.")
    priceCurrency: str | None = Field(default=None, description="Currency of that price.")
    priceDate: date | None = Field(default=None, description="Date of that price.")
    priceSource: str | None = Field(
        default=None, description="Where the price came from (moex, cbr, guldvegt, manual, cash)."
    )
    value: float | None = Field(default=None, description="Value in the position currency.")
    valueBase: float | None = Field(default=None, description="Value in the base currency.")
    fullReturn: float | None = Field(
        default=None,
        description=(
            "Full return ratio: (open value + sale proceeds + actual income − "
            "all purchase costs) / all purchase costs."
        ),
    )
    fullReturnBase: float | None = Field(
        default=None, description="Full return profit in the base currency."
    )
    realizedReturn: float | None = Field(
        default=None,
        description=(
            "Realized return ratio: (sale proceeds + income attributable to sold "
            "units − cost of sold units) / cost of sold units; when nothing was "
            "sold, actual income / all purchase costs."
        ),
    )
    realizedReturnBase: float | None = Field(
        default=None,
        description=(
            "Realized return profit in the base currency, or actual income when "
            "nothing was sold."
        ),
    )
    custodians: list[str] = Field(
        default_factory=list, description="Brokers or storage places of the merged positions."
    )
    priced: bool = Field(description="Whether the position could be valued.")
    unpricedReason: str | None = Field(
        default=None, description="no_instrument, no_price or no_rate when not priced."
    )


class PortfolioClassSummary(BaseModel):
    """Portfolio value of one asset class."""

    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code.")
    value: float = Field(description="Value in the base currency.")
    weight: float = Field(description="Share of the total value (0..1).")


class PortfolioSummary(BaseModel):
    """Current portfolio valuation."""

    baseCurrency: str = Field(description="Base currency of the portfolio.")
    asOf: date = Field(description="Valuation date.")
    totalValue: float = Field(description="Total value in the base currency.")
    byClass: list[PortfolioClassSummary] = Field(description="Value per asset class.")
    positions: list[PortfolioPosition] = Field(description="Valued positions.")
    unpricedCount: int = Field(description="Positions that could not be valued.")
    incomeYearToDate: float = Field(
        default=0.0, description="Actual income of the current year in the base currency."
    )
    incomePlanYearToDate: float = Field(
        default=0.0, description="Planned income of the current year in the base currency."
    )


class ValuationItem(BaseModel):
    """Value of one asset class inside a stored snapshot."""

    assetClassId: int = Field(description="Asset class identifier.")
    assetClassCode: str = Field(description="Asset class code.")
    value: float = Field(description="Value in the snapshot currency.")


class Valuation(BaseModel):
    """A stored portfolio valuation snapshot."""

    id: int = Field(description="Database identifier.")
    valuationDate: date = Field(description="Date of the snapshot.")
    totalValue: float = Field(description="Total value at that date.")
    currency: str = Field(description="Currency of the snapshot.")
    items: list[ValuationItem] = Field(description="Breakdown by asset class.")
    createdAt: datetime = Field(description="Creation timestamp.")


class ValuationBackfillPosition(BaseModel):
    """A report position whose historical months should be backfilled."""

    assetId: int = Field(description="Portfolio position identifier.")
    closingQuantity: float = Field(
        ge=0,
        description="Closing quantity from the broker report; 0 means sold out.",
    )


class ValuationBackfillRequest(BaseModel):
    """Request to build historical monthly snapshots from MOEX data."""

    dateFrom: date = Field(description="First day of the broker report period.")
    dateTo: date = Field(description="Last day of the broker report period.")
    positions: list[ValuationBackfillPosition] = Field(
        min_length=1,
        description="Positions present in the broker report.",
    )


class BackfillSkippedAsset(BaseModel):
    """An asset excluded from historical valuation."""

    assetId: int = Field(description="Position identifier.")
    name: str = Field(description="Position name.")
    isin: str | None = Field(default=None, description="ISIN, if present.")
    reason: str = Field(description="Why the asset was excluded.")


class BackfillSkippedMonth(BaseModel):
    """A month for which no historical snapshot was stored."""

    month: date = Field(description="Month (first day).")
    reason: str = Field(description="Why the month was skipped.")


class BackfillSnapshot(BaseModel):
    """A stored historical snapshot."""

    valuationDate: date = Field(description="Last MOEX trading day of the month.")
    totalValue: float = Field(description="Portfolio value in the base currency.")
    pricedAssets: int = Field(description="Assets included in the valuation.")
    unpricedAssets: int = Field(description="Held assets that could not be valued.")


class ValuationBackfillResult(BaseModel):
    """Result of the valuation backfill task."""

    baseCurrency: str = Field(description="Base currency of the portfolio.")
    dateFrom: date = Field(description="First day of the report period.")
    dateTo: date = Field(description="Last day of the report period.")
    snapshots: list[BackfillSnapshot] = Field(description="Stored snapshots.")
    created: int = Field(description="Snapshots created.")
    updated: int = Field(description="Snapshots updated in place.")
    replaced: int = Field(description="Other same-month snapshots replaced.")
    pricesStored: int = Field(description="MOEX prices inserted or updated.")
    ratesStored: int = Field(description="CBR rates inserted or updated.")
    skippedAssets: list[BackfillSkippedAsset] = Field(
        description="Assets excluded from the historical valuation."
    )
    skippedMonths: list[BackfillSkippedMonth] = Field(
        description="Months without a stored snapshot."
    )


class MonthlyPerformance(BaseModel):
    """Performance of one sub-period between two snapshots."""

    periodDate: date = Field(description="Snapshot date closing the period.")
    value: float = Field(description="Portfolio value at that date.")
    flow: float = Field(
        description=(
            "Net external cash flow in the period "
            "(positive = deposit, negative = withdrawal)."
        )
    )
    returnPct: float | None = Field(
        default=None, description="Time-weighted return of the period, or null."
    )


class Performance(BaseModel):
    """Portfolio performance and risk metrics."""

    baseCurrency: str = Field(description="Base currency of the portfolio.")
    asOf: date = Field(description="Date the metrics were requested.")
    periodStart: date | None = Field(default=None, description="First snapshot date.")
    periodEnd: date | None = Field(default=None, description="Last snapshot date.")
    initialValue: float | None = Field(default=None, description="Value at the first snapshot.")
    finalValue: float | None = Field(default=None, description="Value at the last snapshot.")
    contributions: float = Field(description="Money deposited during the period.")
    withdrawals: float = Field(description="Money withdrawn during the period.")
    income: float = Field(
        default=0.0,
        description=(
            "Income received during the period (informational; it is already "
            "included in cash balances and therefore in portfolio value)."
        ),
    )
    simpleReturn: float | None = Field(
        default=None, description="Simple return over the whole period."
    )
    twr: float | None = Field(default=None, description="Time-weighted return.")
    annualizedTwr: float | None = Field(default=None, description="Annualised TWR.")
    xirr: float | None = Field(default=None, description="Money-weighted return (XIRR).")
    volatility: float | None = Field(
        default=None, description="Annualised volatility of period returns."
    )
    maxDrawdown: float | None = Field(
        default=None, description="Maximum drawdown of the TWR index (negative or zero)."
    )
    sharpe: float | None = Field(default=None, description="Sharpe ratio.")
    sortino: float | None = Field(default=None, description="Sortino ratio.")
    periods: int = Field(description="Number of sub-periods with a computed return.")
    monthly: list[MonthlyPerformance] = Field(description="Per-period details.")


class IncomePlanFact(BaseModel):
    """Planned and actual income of a position (or of the portfolio) per month."""

    id: int = Field(description="Database identifier.")
    assetId: int | None = Field(default=None, description="Income source position, or null.")
    month: date = Field(description="Income month (always the first day).")
    incomeType: IncomeType = Field(description="dividend, coupon, interest or other.")
    currency: str = Field(description="Currency of the amounts.")
    plannedAmount: float | None = Field(default=None, description="Planned amount before tax.")
    plannedAmountNet: float | None = Field(
        default=None, description="Planned amount after income tax."
    )
    actualAmount: float | None = Field(default=None, description="Actual amount received.")
    creditCash: bool = Field(
        default=True,
        description="Whether actual income is automatically mirrored to a CASH row.",
    )
    note: str | None = Field(default=None, description="Free-form note.")


class IncomePage(BaseModel):
    """A page of income plan/fact rows."""

    items: list[IncomePlanFact] = Field(description="Income rows on this page.")
    total: int = Field(description="Total income rows matching the filters.")
    limit: int = Field(description="Requested page size.")
    offset: int = Field(description="Offset of the first item in the result set.")


class IncomeCreate(BaseModel):
    """Payload for adding a planned/actual income row."""

    month: date = Field(description="Income month; normalised to the first day.")
    incomeType: IncomeType = Field(description="dividend, coupon, interest or other.")
    assetId: int | None = Field(default=None, description="Income source position.")
    currency: str | None = Field(
        default=None,
        pattern=CURRENCY_PATTERN,
        description="Defaults to the position currency, otherwise the base currency.",
    )
    plannedAmount: float | None = Field(default=None, ge=0)
    actualAmount: float | None = Field(default=None, ge=0)
    cashAssetId: int | None = Field(
        default=None,
        description=(
            "CASH position credited by an actual income payment. When omitted, "
            "the only CASH position with the matching custodian and currency is used."
        ),
    )
    creditCash: bool = Field(
        default=True,
        description=(
            "Create the linked INCOME_SETTLEMENT CASH trade for actualAmount. "
            "Set to false when cash movements are imported separately."
        ),
    )
    note: str | None = Field(default=None, max_length=512)


class IncomeUpdate(BaseModel):
    """Payload for correcting an income row."""

    month: date | None = Field(default=None, description="Income month; normalised to the first day.")
    incomeType: IncomeType | None = None
    assetId: int | None = Field(default=None, description="Income source position; null clears it.")
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    plannedAmount: float | None = Field(default=None, ge=0)
    actualAmount: float | None = Field(default=None, ge=0)
    cashAssetId: int | None = Field(
        default=None, description="CASH position credited by the actual income payment."
    )
    note: str | None = Field(default=None, max_length=512)


class MonthlyIncome(BaseModel):
    """Plan and fact of one month in the base currency."""

    month: date = Field(description="Month (first day).")
    plannedBase: float = Field(description="Planned income converted to the base currency.")
    actualBase: float = Field(description="Actual income converted to the base currency.")
    planCount: int = Field(description="Rows that have a planned amount.")
    factCount: int = Field(description="Rows that have an actual amount.")


class IncomeSummary(BaseModel):
    """Income plan/fact for a year."""

    baseCurrency: str = Field(description="Base currency of the portfolio.")
    year: int = Field(description="Reporting year.")
    months: list[MonthlyIncome] = Field(description="Plan and fact per month.")
    plannedYearToDate: float = Field(description="Planned income for the year so far.")
    actualYearToDate: float = Field(description="Actual income for the year so far.")
    unconvertedCount: int = Field(
        description="Rows skipped because the currency rate is unknown."
    )
