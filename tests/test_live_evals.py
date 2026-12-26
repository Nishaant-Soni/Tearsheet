"""Answer every question in evaluation.xml through the server's tools (live).

The expected answers come from evals/ground_truth.py, which does not use the server. A
failure means a tool changed behavior, a tool is wrong, or Yahoo revised its data.
"""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.test_live import call

pytestmark = [pytest.mark.live, pytest.mark.anyio]

XML = Path(__file__).resolve().parent.parent / "evaluation.xml"
EXPECTED = [pair.findtext("answer") for pair in ET.parse(XML).getroot().iter("qa_pair")]


def top(values: dict[str, float], dp: int, pick=max) -> str:
    winner = pick(values, key=values.get)
    return f"{winner}:{values[winner]:.{dp}f}"


async def dividends(ticker: str, first: str, last: str) -> float:
    r = await call("tearsheet_get_dividends", {"ticker": ticker, "start_date": first})
    return sum(d["value"] for d in r["dividends"] if d["date"] <= last)


async def backtest(ticker: str, short: int, long: int, start: str, end: str) -> dict:
    args = {"short_window": short, "long_window": long, "adjusted": False}
    return await call(
        "tearsheet_backtest_ma_crossover",
        {"ticker": ticker, "start_date": start, "end_date": end, **args},
    )


async def rsi_peak(ticker: str, year: int) -> tuple[float, str]:
    r = await call(
        "tearsheet_calculate_indicator",
        {
            "ticker": ticker,
            "indicator": "rsi",
            "start_date": f"{year}-01-01",
            "end_date": f"{year}-12-31",
        },
    )
    s = r["summary"]["rsi"]
    return s["max"], s["max_date"]


async def fiscal(ticker: str, metrics: list[str]) -> dict[str, dict]:
    r = await call("tearsheet_get_fundamentals", {"ticker": ticker, "metrics": metrics})
    return {
        p["period_end"][:4]: {**p["metrics"], **r["inputs_used"][p["period_end"]]}
        for p in r["periods"]
    }


async def q1():
    growth = {}
    for t in ("KO", "PEP", "PG", "JNJ", "MCD", "WMT"):
        old = await dividends(t, "2022-01-01", "2022-12-31")
        growth[t] = (await dividends(t, "2024-01-01", "2024-12-31") / old - 1) * 100
    return top(growth, 1)


async def q2():
    total = 0
    for t in ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "NVDA"):
        r = await backtest(t, 20, 50, "2023-01-01", "2025-12-31")
        total += len([d for d in r["buy_signal_dates"] if d >= "2023-01-01"])
    return str(total)


async def q3():
    returns = {}
    for t in ("AMZN", "TSLA", "NFLX", "AMD"):
        r = await backtest(t, 50, 200, "2020-01-01", "2024-12-31")
        returns[t] = r["total_return"] * 100
    return top(returns, 0)


async def q4():
    falls = {}
    for t in ("AMZN", "TSLA", "NFLX", "AMD", "BRK-B"):
        r = await backtest(t, 20, 100, "2021-01-01", "2025-12-31")
        falls[t] = -r["max_drawdown"] * 100
    return top(falls, 1, min)


async def q5():
    peaks = {
        t: await rsi_peak(t, 2024) for t in ("AMZN", "TSLA", "NFLX", "AMD", "BRK-B")
    }
    winner = max(peaks, key=peaks.get)
    return f"{winner}:{peaks[winner][1]}"


async def q6():
    returns = {}
    for t in ("SBUX", "MCD", "BKNG", "LOW", "YUM", "HD", "ORLY"):
        year = (await fiscal(t, ["roa", "roe"]))["2025"]
        if year["stockholders_equity"] < 0:
            returns[t] = year["roa"] * 100
    return top(returns, 1)


async def q7():
    change = {}
    for t in ("AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA"):
        years = await fiscal(t, ["fcf_margin"])
        change[t] = (years["2025"]["fcf_margin"] - years["2024"]["fcf_margin"]) * 100
    return top(change, 1, min)


async def q8():
    tickers = ["KO", "PEP", "PG", "JNJ", "ABBV"]
    r = await call(
        "tearsheet_get_price_history",
        {
            "tickers": tickers,
            "start_date": "2026-09-25",
            "end_date": "2026-09-30",
            "adjusted": False,
        },
    )
    closes = {x["ticker"]: x["summary"]["last_close"] for x in r["results"]}
    paid = {t: await dividends(t, "2026-01-01", "2026-09-30") for t in tickers}
    return top({t: paid[t] / closes[t] * 100 for t in tickers}, 2)


async def q9():
    rates = {}
    for t in ("NFLX", "LLY", "AVGO", "COST", "META"):
        r = await call(
            "tearsheet_get_financial_statement",
            {"ticker": t, "statement": "income_statement"},
        )
        by_year = {
            p["period_end"][:4]: p["fields"]["revenue"] for p in r["fiscal_periods"]
        }
        g = await call(
            "tearsheet_calculate_growth_rates",
            {"values": [by_year[y] for y in ("2023", "2024", "2025")]},
        )
        rates[t] = g["cagr"] * 100
    return top(rates, 1)


async def q10():
    r = await call(
        "tearsheet_get_price_history",
        {
            "tickers": ["SHOP", "UBER", "AMD", "NFLX", "TSLA", "SNAP"],
            "start_date": "2022-01-01",
            "end_date": "2022-12-31",
        },
    )
    worst = min(r["results"], key=lambda x: x["summary"]["period_return"])["ticker"]
    return f"{worst}:{(await rsi_peak(worst, 2023))[1]}"


@pytest.mark.parametrize("n", range(1, 11))
async def test_tools_reach_the_expected_answer(n):
    solvers = [q1, q2, q3, q4, q5, q6, q7, q8, q9, q10]
    assert len(EXPECTED) == len(solvers)
    assert await solvers[n - 1]() == EXPECTED[n - 1]
