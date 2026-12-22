from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

from .base import PriceQuote, TextFetcher
from .http import fetch_text

# ISO 4217 metal codes mapped to the gûldvegt quote names.
METAL_NAMES = {"XAU": "gold", "XAG": "silver"}
QUOTE_CURRENCY = "RUB"
PRICE_QUANT = Decimal("0.00000001")
TOKEN_TTL_SECONDS = 300

# The current gûldvegt coin providers expose gold coins only; the coin quote
# schema has no metal field, so only gold positions can be matched.
COIN_METAL_CODE = "XAU"


@dataclass(frozen=True)
class BullionQuote:
    """One bullion quote: the price of a bar of the given weight."""

    metal: str
    weight: Decimal
    buy_price: Decimal
    currency: str


@dataclass(frozen=True)
class CoinQuote:
    """One coin quote: the price of one coin."""

    name: str
    dealer: str
    weight: Decimal
    buy_price: Decimal
    currency: str


def _encode_segment(value: dict[str, Any]) -> str:
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_bearer_token(
    secret: str,
    *,
    name: str = "eign",
    ttl_seconds: int = TOKEN_TTL_SECONDS,
    now: int | None = None,
) -> str:
    """Build an HS256 JWT accepted by the gûldvegt service."""
    if not secret:
        raise ValueError("guldvegt secret is not configured")
    issued_at = int(time.time()) if now is None else now
    header = _encode_segment({"alg": "HS256", "typ": "JWT"})
    payload = _encode_segment(
        {
            "name": name,
            "role": "reader",
            "exp": issued_at + ttl_seconds,
        }
    )
    signing_input = f"{header}.{payload}"
    signature = hmac.new(
        secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    return f"{signing_input}.{encoded_signature}"


def auth_headers(secret: str, **kwargs: Any) -> dict[str, str]:
    """Return authorization headers for a gûldvegt request."""
    return {"Authorization": f"Bearer {make_bearer_token(secret, **kwargs)}"}


def _decode_decimal(value: Any) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _decode_currency(record: dict[str, Any]) -> str:
    return str(record.get("currency") or QUOTE_CURRENCY).strip().upper()


def fetch_bullion_quotes(
    *, base_url: str, fetcher: TextFetcher = fetch_text
) -> list[BullionQuote]:
    """Fetch all precious metals bullion quotes from gûldvegt."""
    payload: Any = json.loads(fetcher(f"{base_url.rstrip('/')}/quotes/bullions"))
    if not isinstance(payload, list):
        return []

    quotes: list[BullionQuote] = []
    for item in cast(list[Any], payload):
        if not isinstance(item, dict):
            continue
        record = cast(dict[str, Any], item)
        metal = str(record.get("metal") or "").strip().lower()
        weight = _decode_decimal(record.get("weight"))
        buy_price = _decode_decimal(record.get("buyPrice"))
        if not metal or weight is None or buy_price is None:
            continue
        quotes.append(
            BullionQuote(
                metal=metal,
                weight=weight,
                buy_price=buy_price,
                currency=_decode_currency(record),
            )
        )
    return quotes


def fetch_coin_quotes(
    *, base_url: str, fetcher: TextFetcher = fetch_text
) -> list[CoinQuote]:
    """Fetch all investment coin quotes from gûldvegt."""
    payload: Any = json.loads(fetcher(f"{base_url.rstrip('/')}/quotes/coins"))
    if not isinstance(payload, list):
        return []

    quotes: list[CoinQuote] = []
    for item in cast(list[Any], payload):
        if not isinstance(item, dict):
            continue
        record = cast(dict[str, Any], item)
        weight = _decode_decimal(record.get("weight"))
        buy_price = _decode_decimal(record.get("buyPrice"))
        if weight is None or buy_price is None:
            continue
        quotes.append(
            CoinQuote(
                name=str(record.get("name") or "").strip(),
                dealer=str(record.get("dealer") or "").strip(),
                weight=weight,
                buy_price=buy_price,
                currency=_decode_currency(record),
            )
        )
    return quotes


def max_bullion_quote(
    quotes: Sequence[BullionQuote], metal_code: str, weight: Decimal
) -> PriceQuote | None:
    """Return the highest buy price per gram for a bullion of the given weight."""
    metal = METAL_NAMES.get(metal_code.strip().upper())
    if metal is None:
        return None
    matching = [
        quote
        for quote in quotes
        if quote.metal == metal and quote.weight == weight and quote.currency == QUOTE_CURRENCY
    ]
    if not matching:
        return None
    best = max(matching, key=lambda quote: quote.buy_price)
    return PriceQuote(
        price=(best.buy_price / best.weight).quantize(
            PRICE_QUANT, rounding=ROUND_HALF_UP
        ),
        currency=best.currency,
        source="guldvegt",
    )


def max_bullion_price_per_gram(
    quotes: Sequence[BullionQuote], metal_code: str
) -> PriceQuote | None:
    """Return the highest buy price per gram across all bullion weights."""
    metal = METAL_NAMES.get(metal_code.strip().upper())
    if metal is None:
        return None
    matching = [
        quote
        for quote in quotes
        if quote.metal == metal and quote.currency == QUOTE_CURRENCY
    ]
    if not matching:
        return None
    best = max(matching, key=lambda quote: quote.buy_price / quote.weight)
    return PriceQuote(
        price=(best.buy_price / best.weight).quantize(
            PRICE_QUANT, rounding=ROUND_HALF_UP
        ),
        currency=best.currency,
        source="guldvegt",
    )


def max_coin_quote(
    quotes: Sequence[CoinQuote], weight: Decimal, *, metal_code: str = COIN_METAL_CODE
) -> PriceQuote | None:
    """Return the highest buy price per coin for coins of the given weight."""
    if metal_code.strip().upper() != COIN_METAL_CODE:
        return None
    matching = [
        quote
        for quote in quotes
        if quote.weight == weight and quote.currency == QUOTE_CURRENCY
    ]
    if not matching:
        return None
    best = max(matching, key=lambda quote: quote.buy_price)
    return PriceQuote(
        price=best.buy_price.quantize(PRICE_QUANT, rounding=ROUND_HALF_UP),
        currency=best.currency,
        source="guldvegt",
    )
