"""Offline tests of the market data providers (recorded payloads)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import date
from decimal import Decimal
from typing import Any

from app.marketdata import cbr, guldvegt, moex


class FakeFetcher:
    """Routes URLs to recorded payloads by substring."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses
        self.calls: list[str] = []

    def __call__(self, url: str) -> str:
        self.calls.append(url)
        for fragment, payload in self._responses.items():
            if fragment in url:
                return payload if isinstance(payload, str) else json.dumps(payload)
        raise AssertionError(f"unexpected URL: {url}")


def _table(columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    return {"columns": columns, "data": rows}


def test_moex_share_price() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=SBER": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["SBER", "RU0009029540", 1]],
                )
            },
            "/iss/securities/SBER.json": {
                "boards": _table(
                    ["secid", "boardid", "market", "engine", "is_traded", "is_primary", "currencyid", "unit"],
                    [["SBER", "TQBR", "shares", "stock", 1, 1, "RUB", "M"]],
                ),
                "description": _table(["name", "title", "value"], []),
            },
            "only=marketdata": {
                "marketdata": _table(
                    ["SECID", "LAST", "LCURRENTPRICE"], [["SBER", 286.24, 286.22]]
                )
            },
        }
    )

    quote = moex.fetch_quote("SBER", fetcher=fetcher)
    assert quote is not None
    assert quote.price == Decimal("286.24000000")
    assert quote.currency == "RUB"
    assert quote.source == "moex"


def test_moex_falls_back_to_previous_trading_day_close() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=SBER": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["SBER", "RU0009029540", 1]],
                )
            },
            "/iss/securities/SBER.json": {
                "boards": _table(
                    ["secid", "boardid", "market", "engine", "is_traded", "is_primary", "currencyid", "unit"],
                    [["SBER", "TQBR", "shares", "stock", 1, 1, "RUB", "M"]],
                ),
                "description": _table(["name", "title", "value"], []),
            },
            "only=marketdata": {
                "marketdata": _table(
                    ["SECID", "LAST", "LCURRENTPRICE", "MARKETPRICE"],
                    [["SBER", None, None, 272.21]],
                )
            },
            "only=history": {
                "history": _table(
                    ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"],
                    [
                        ["2026-12-17", 273.43, 273.53],
                        ["2026-12-18", 270.04, 270.02],
                    ],
                )
            },
        }
    )

    quote = moex.fetch_quote("SBER", fetcher=fetcher, as_of=date(2026, 12, 21))

    assert quote is not None
    assert quote.price == Decimal("270.04000000")
    assert any("only=history" in url for url in fetcher.calls)
    assert any("from=2026-11-21" in url for url in fetcher.calls)
    assert any("till=2026-12-20" in url for url in fetcher.calls)


def test_moex_bond_price_is_converted_from_percent_of_face_value() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=SU26238RMFS4": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["SU26238RMFS4", "RU000A1038V6", 1]],
                )
            },
            "/iss/securities/SU26238RMFS4.json": {
                "boards": _table(
                    ["secid", "boardid", "market", "engine", "is_traded", "is_primary", "currencyid", "unit"],
                    [["SU26238RMFS4", "TQOB", "bonds", "stock", 1, 1, "RUB", "%"]],
                ),
                "description": _table(
                    ["name", "title", "value"], [["FACEVALUE", "Номинал", 1000]]
                ),
            },
            "only=marketdata": {
                "marketdata": _table(
                    ["SECID", "LAST", "LCURRENTPRICE"], [["SU26238RMFS4", 50.633, 50.636]]
                )
            },
        }
    )

    quote = moex.fetch_quote("SU26238RMFS4", fetcher=fetcher)
    assert quote is not None
    assert quote.price == Decimal("506.33000000")


def test_moex_returns_none_for_an_unknown_instrument() -> None:
    fetcher = FakeFetcher(
        {"iss/securities.json?q=UNKNOWN": {"securities": _table(["secid", "is_traded"], [])}}
    )
    assert moex.fetch_quote("UNKNOWN", fetcher=fetcher) is None


def test_cbr_rates_are_normalised_per_unit() -> None:
    xml = """<?xml version="1.0" encoding="windows-1251"?>
    <ValCurs Date="21.11.2025" name="Foreign Currency Market">
      <Valute ID="R01235">
        <NumCode>840</NumCode>
        <CharCode>USD</CharCode>
        <Nominal>1</Nominal>
        <Name>Доллар США</Name>
        <Value>80,5000</Value>
      </Valute>
      <Valute ID="R01335">
        <NumCode>398</NumCode>
        <CharCode>KZT</CharCode>
        <Nominal>100</Nominal>
        <Name>Казахстанских тенге</Name>
        <Value>16,0000</Value>
      </Valute>
    </ValCurs>"""
    fetcher = FakeFetcher({"XML_daily": xml})

    rates = cbr.fetch_rates(fetcher=fetcher)
    assert rates is not None
    assert rates.date.isoformat() == "2025-11-21"
    assert rates.rates["RUB"] == Decimal(1)
    assert rates.rates["USD"] == Decimal("80.5")
    assert rates.rates["KZT"] == Decimal("0.16")


def test_cbr_rates_can_be_requested_for_a_historical_date() -> None:
    xml = """<?xml version="1.0" encoding="windows-1251"?>
    <ValCurs Date="31.01.2022" name="Foreign Currency Market">
      <Valute ID="R01235">
        <NumCode>840</NumCode>
        <CharCode>USD</CharCode>
        <Nominal>1</Nominal>
        <Name>Доллар США</Name>
        <Value>77,7730</Value>
      </Valute>
    </ValCurs>"""
    fetcher = FakeFetcher({"date_req=31/01/2022": xml})

    rates = cbr.fetch_rates(fetcher=fetcher, as_of=date(2022, 1, 31))
    assert rates is not None
    assert rates.date == date(2022, 1, 31)
    assert rates.rates["USD"] == Decimal("77.773")


def test_moex_history_returns_daily_closes_and_converts_bonds() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=RU000A1038V6": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["SU26238RMFS4", "RU000A1038V6", 1]],
                )
            },
            "/iss/securities/SU26238RMFS4.json": {
                "boards": _table(
                    ["secid", "boardid", "market", "engine", "is_traded", "is_primary", "currencyid", "unit"],
                    [["SU26238RMFS4", "TQOB", "bonds", "stock", 1, 1, "RUB", "%"]],
                ),
                "description": _table(
                    ["name", "title", "value"], [["FACEVALUE", "Номинал", 1000]]
                ),
            },
            "only=history": {
                "history": _table(
                    ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"],
                    [
                        ["2022-01-28", 50.633, 50.636],
                        ["2022-01-31", 0, 51.0],
                    ],
                )
            },
        }
    )

    quotes = moex.fetch_history(
        "RU000A1038V6",
        fetcher=fetcher,
        date_from=date(2022, 1, 1),
        date_to=date(2022, 1, 31),
        require_exact=True,
    )
    assert [quote.date for quote in quotes] == [
        date(2022, 1, 28),
        date(2022, 1, 31),
    ]
    assert quotes[0].price == Decimal("506.33000000")
    assert quotes[1].price == Decimal("510.00000000")
    assert quotes[0].currency == "RUB"


def test_moex_history_follows_the_cursor_pagination() -> None:
    calls: list[str] = []

    class PaginatedFetcher:
        def __call__(self, url: str) -> str:
            calls.append(url)
            if "iss/securities.json?q=SBER" in url:
                return json.dumps(
                    {
                        "securities": _table(
                            ["secid", "isin", "is_traded"],
                            [["SBER", "RU0009029540", 1]],
                        )
                    }
                )
            if "/iss/securities/SBER.json" in url:
                return json.dumps(
                    {
                        "boards": _table(
                            [
                                "secid",
                                "boardid",
                                "market",
                                "engine",
                                "is_traded",
                                "is_primary",
                                "currencyid",
                                "unit",
                            ],
                            [["SBER", "TQBR", "shares", "stock", 1, 1, "RUB", "M"]],
                        ),
                        "description": _table(["name", "title", "value"], []),
                    }
                )
            if "only=history" in url:
                page = "&start=2" in url
                rows = (
                    [["2022-01-31", 260]]
                    if page
                    else [["2022-01-14", 250], ["2022-01-17", 255]]
                )
                return json.dumps(
                    {
                        "history": _table(
                            ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"], rows
                        ),
                        "history.cursor": _table(
                            ["INDEX", "TOTAL", "PAGESIZE"], [[2 if page else 0, 3, 2]]
                        ),
                    }
                )
            raise AssertionError(f"unexpected URL: {url}")

    quotes = moex.fetch_history(
        "SBER",
        fetcher=PaginatedFetcher(),
        date_from=date(2022, 1, 1),
        date_to=date(2022, 1, 31),
    )
    assert [quote.date for quote in quotes] == [
        date(2022, 1, 14),
        date(2022, 1, 17),
        date(2022, 1, 31),
    ]
    assert any("history.cursor" in url for url in calls)
    assert any("start=2" in url for url in calls)


def test_moex_history_merges_boards_when_a_security_moves_from_tqif() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=RU000A104172": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["RU000A104172", "RU000A104172", 1]],
                )
            },
            "/iss/securities/RU000A104172.json": {
                "boards": _table(
                    [
                        "secid",
                        "boardid",
                        "market",
                        "engine",
                        "is_traded",
                        "is_primary",
                        "currencyid",
                        "unit",
                        "history_from",
                        "history_till",
                    ],
                    [
                        [
                            "RU000A104172",
                            "TQBR",
                            "shares",
                            "stock",
                            1,
                            1,
                            "RUB",
                            "M",
                            "2026-06-22",
                            "2026-12-30",
                        ],
                        [
                            "RU000A104172",
                            "TQIF",
                            "shares",
                            "stock",
                            0,
                            0,
                            "RUB",
                            "M",
                            "2021-12-30",
                            "2026-06-19",
                        ],
                    ],
                ),
                "description": _table(["name", "title", "value"], []),
            },
            "/boards/TQIF/securities/RU000A104172.json": {
                "history": _table(
                    ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"],
                    [
                        ["2025-01-31", 1729],
                        ["2026-06-19", 1110],
                    ],
                )
            },
            "/boards/TQBR/securities/RU000A104172.json": {
                "history": _table(
                    ["TRADEDATE", "CLOSE", "LEGALCLOSEPRICE"],
                    [["2026-06-22", 1120]],
                )
            },
        }
    )

    quotes = moex.fetch_history(
        "RU000A104172",
        fetcher=fetcher,
        date_from=date(2025, 1, 1),
        date_to=date(2026, 7, 31),
        require_exact=True,
    )
    assert [quote.date for quote in quotes] == [
        date(2025, 1, 31),
        date(2026, 6, 19),
        date(2026, 6, 22),
    ]
    assert quotes[0].price == Decimal("1729.00000000")
    assert any("/boards/TQIF/" in url for url in fetcher.calls)
    assert any("/boards/TQBR/" in url for url in fetcher.calls)


def test_moex_history_requires_an_exact_isin_match() -> None:
    fetcher = FakeFetcher(
        {
            "iss/securities.json?q=RU0000000000": {
                "securities": _table(
                    ["secid", "isin", "is_traded"],
                    [["OTHER", "RU9999999999", 1]],
                )
            }
        }
    )
    assert (
        moex.fetch_history(
            "RU0000000000",
            fetcher=fetcher,
            date_from=date(2022, 1, 1),
            date_to=date(2022, 1, 31),
            require_exact=True,
        )
        == []
    )


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def test_guldvegt_bearer_token_is_hs256_reader_jwt() -> None:
    token = guldvegt.make_bearer_token("secret", now=1000, ttl_seconds=60)
    header_segment, payload_segment, signature_segment = token.split(".")

    header = json.loads(_b64url_decode(header_segment))
    payload = json.loads(_b64url_decode(payload_segment))
    assert header == {"alg": "HS256", "typ": "JWT"}
    assert payload == {"exp": 1060, "name": "eign", "role": "reader"}

    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    expected = hmac.new(b"secret", signing_input, hashlib.sha256).digest()
    assert signature_segment == base64.urlsafe_b64encode(expected).rstrip(b"=").decode("ascii")


def test_guldvegt_bullion_quotes_use_the_maximum_buy_price_for_weight() -> None:
    payload: list[dict[str, Any]] = [
        {"metal": "gold", "weight": 100, "buyPrice": 650000, "currency": "RUB"},
        {"metal": "gold", "weight": 100, "buyPrice": 660000, "currency": "RUB"},
        {"metal": "gold", "weight": 1, "buyPrice": 7000, "currency": "RUB"},
        {"metal": "silver", "weight": 100, "buyPrice": 9000, "currency": "RUB"},
        {"metal": "gold", "weight": 100, "buyPrice": 999999, "currency": "USD"},
    ]
    fetcher = FakeFetcher({"quotes/bullions": payload})
    quotes = guldvegt.fetch_bullion_quotes(
        base_url="http://guldvegt:9080", fetcher=fetcher
    )

    quote = guldvegt.max_bullion_quote(quotes, "XAU", Decimal("100"))
    assert quote is not None
    assert quote.price == Decimal("6600")
    assert quote.currency == "RUB"
    assert quote.source == "guldvegt"
    quote_one_gram = guldvegt.max_bullion_quote(quotes, "XAU", Decimal("1"))
    assert quote_one_gram is not None
    assert quote_one_gram.price == Decimal("7000")
    assert guldvegt.max_bullion_quote(quotes, "XAU", Decimal("10")) is None
    assert guldvegt.max_bullion_quote(quotes, "XPT", Decimal("100")) is None
    quote_per_gram = guldvegt.max_bullion_price_per_gram(quotes, "XAU")
    assert quote_per_gram is not None
    assert quote_per_gram.price == Decimal("7000")
    assert guldvegt.max_bullion_price_per_gram(quotes, "XPT") is None


def test_guldvegt_coin_quotes_use_the_maximum_buy_price_for_weight() -> None:
    payload: list[dict[str, Any]] = [
        {"name": "Георгий", "dealer": "Sberbank", "weight": 15.55, "buyPrice": 50000, "currency": "RUB"},
        {"name": "Георгий", "dealer": "ВТБ", "weight": 15.55, "buyPrice": 52000, "currency": "RUB"},
        {"name": "Другой", "dealer": "Дилер", "weight": 7.78, "buyPrice": 30000, "currency": "RUB"},
        {"name": "USD", "dealer": "Дилер", "weight": 15.55, "buyPrice": 999999, "currency": "USD"},
    ]
    fetcher = FakeFetcher({"quotes/coins": payload})
    quotes = guldvegt.fetch_coin_quotes(
        base_url="http://guldvegt:9080", fetcher=fetcher
    )

    quote = guldvegt.max_coin_quote(quotes, Decimal("15.55"))
    assert quote is not None
    assert quote.price == Decimal("52000")
    assert quote.currency == "RUB"
    assert quote.source == "guldvegt"
    quote_small = guldvegt.max_coin_quote(quotes, Decimal("7.78"))
    assert quote_small is not None
    assert quote_small.price == Decimal("30000")
    assert guldvegt.max_coin_quote(quotes, Decimal("1")) is None
    assert guldvegt.max_coin_quote(quotes, Decimal("15.55"), metal_code="XAG") is None
