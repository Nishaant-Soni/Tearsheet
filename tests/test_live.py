"""Optional live checks against Yahoo Finance. Skipped by default.

Run with: uv run pytest -m live
Values come from fixed historical windows (the eval questions), so they are stable.
"""

import pytest
from mcp import Client

import main

pytestmark = [pytest.mark.live, pytest.mark.anyio]


async def call(name: str, args: dict) -> dict:
    async with Client(main.mcp) as client:
        r = await client.call_tool(name, args)
    assert not r.is_error, r.content[0].text
    return r.structured_content


async def test_quote_and_history():
    q = await call("tearsheet_get_quote", {"ticker": "AAPL"})
    assert q["last_price"] > 0 and q["currency"] == "USD"
    h = await call(
        "tearsheet_get_price_history",
        {"tickers": ["MSFT"], "start_date": "2023-01-01", "end_date": "2023-12-31"},
    )
    assert h["results"][0]["summary"]["last_date"] == "2023-12-29"


async def test_splits_eval_q1():
    s = await call("tearsheet_get_splits", {"ticker": "CMG"})
    assert {"date": "2024-06-26", "value": 50.0} in s["splits"]


async def test_backtest_warmup_catches_early_cross():
    # Eval v1 Q4 defined MAs from in-range bars only (first GOOGL buy 2023-03-27).
    # With warm-up the MAs exist from 2023-01-03, so an earlier cross appears, and
    # later crosses are unchanged because an SMA only uses its last N bars.
    r = await call(
        "tearsheet_backtest_ma_crossover",
        {
            "ticker": "GOOGL",
            "start_date": "2023-01-01",
            "end_date": "2023-12-31",
            "short_window": 20,
            "long_window": 50,
        },
    )
    assert r["warmup_bars_used"] == 51
    assert r["buy_signal_dates"][0] == "2023-02-01"
    assert "2023-03-27" in r["buy_signal_dates"]


async def test_fundamentals_eval_q8():
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": "AAPL", "metrics": ["debt_to_equity"]}
    )
    fy2025 = next(p for p in r["periods"] if p["period_end"].startswith("2025"))
    assert round(fy2025["metrics"]["debt_to_equity"], 2) == 1.34


@pytest.mark.parametrize("ticker", ["SBUX", "MCD", "BKNG"])
async def test_negative_equity_roe_is_null(ticker):
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": ticker, "metrics": ["roe", "roa"]}
    )
    negative = [
        p
        for p in r["periods"]
        if (r["inputs_used"][p["period_end"]].get("stockholders_equity") or 0) <= 0
        and r["inputs_used"][p["period_end"]].get("stockholders_equity") is not None
    ]
    assert negative, f"{ticker} no longer reports negative equity; pick another ticker"
    for p in negative:
        assert p["metrics"]["roe"] is None


@pytest.mark.parametrize("ticker", ["AAPL", "BRK-B", "TSM", "BP.L"])
async def test_pe_ratio_is_reported_and_plausible(ticker):
    # Catches Yahoo dropping EPS, ADR/share-class mismatches and pence vs pounds.
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": ticker, "metrics": ["pe_ratio"]}
    )
    assert r["periods"], r["notes"]
    assert 2 < r["periods"][0]["metrics"]["pe_ratio"] < 200


@pytest.mark.parametrize("ticker", ["AAPL", "BRK-B", "BP", "HSBC"])
async def test_pb_ratio_is_plausible_for_adrs_and_share_classes(ticker):
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": ticker, "metrics": ["pb_ratio"]}
    )
    pb = r["periods"][0]["metrics"]["pb_ratio"]
    q = await call("tearsheet_get_quote", {"ticker": ticker})
    equity = next(iter(r["inputs_used"].values()))["stockholders_equity"]
    assert pb == pytest.approx(q["market_cap"] / equity, rel=0.05)
    assert 0.3 < pb < (100 if ticker == "AAPL" else 5)


async def test_small_price_quote_is_not_rounded_to_zero():
    q = await call("tearsheet_get_quote", {"ticker": "SHIB-USD"})
    assert 0 < q["last_price"] < 0.01 and q["previous_close"] > 0
    assert q["change_pct"] == pytest.approx(
        q["last_price"] / q["previous_close"] - 1, abs=2e-4
    )


@pytest.mark.parametrize("ticker", ["TSCO.L", "SBK.JO", "LUMI.TA"])
async def test_pb_ratio_for_prices_quoted_in_hundredths(ticker):
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": ticker, "metrics": ["pb_ratio"]}
    )
    assert r["periods"], r["notes"]
    assert 0.2 < r["periods"][0]["metrics"]["pb_ratio"] < 20


async def test_revenue_matches_the_company_filing():
    # From Meta's 2024 annual report, not from Yahoo: the eval answers share Yahoo's
    # rows with the server, so they cannot catch a wrong row.
    r = await call(
        "tearsheet_get_financial_statement",
        {"ticker": "META", "statement": "income_statement"},
    )
    by_end = {p["period_end"]: p["fields"]["revenue"] for p in r["fiscal_periods"]}
    assert by_end["2024-12-31"] == 164_501_000_000
