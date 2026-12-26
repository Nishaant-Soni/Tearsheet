"""Independent ground truth for evaluation.xml (10 multi-step questions).

Computes every answer with yfinance and pandas directly. Nothing here imports the
server code, so bugs in the tools cannot leak into the expected answers.
tests/test_live_evals.py answers the same questions through the server's tools.

Usage (from the repo root, needs network):
    uv run python evals/ground_truth.py              # print answers and checks
    uv run python evals/ground_truth.py --write-xml  # also regenerate evaluation.xml

Answers use fixed past windows. Prices are split-adjusted but not dividend-adjusted, or
the tickers pay no dividends, so later dividends cannot change an answer. A winner or a
rounding that is too close to call prints a warning.
"""

import argparse
import math
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
import pandas as pd
import yfinance as yf

XML_PATH = Path(__file__).resolve().parent.parent / "evaluation.xml"
COST = 0.0005  # 5 bps per fill


@dataclass
class Result:
    answer: str
    details: dict
    warnings: list[str] = field(default_factory=list)


@dataclass
class Question:
    text: str
    tools: str
    compute: Callable[[], Result]


def each(fn: Callable, tickers: list[str]) -> dict:
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(tickers, pool.map(fn, tickers)))


def bars(ticker: str, start: str, end: str) -> pd.DataFrame:
    """Daily bars, split-adjusted only; `end` is exclusive."""
    df = yf.Ticker(ticker).history(start=start, end=end, auto_adjust=False)
    if df.empty:
        raise RuntimeError(f"no price data for {ticker}")
    df.index = df.index.tz_localize(None).normalize()
    return df


def dividends(ticker: str, first: str, last: str) -> float:
    d = yf.Ticker(ticker).dividends
    d.index = d.index.tz_localize(None).normalize()
    return float(d[(d.index >= first) & (d.index <= last)].sum())


def value(ticker: str, statement: str, year: int, *labels: str) -> float:
    """First reported label in the fiscal period ending in `year`."""
    df = getattr(yf.Ticker(ticker), statement)
    cols = [c for c in df.columns if pd.Timestamp(c).year == year]
    if len(cols) != 1:
        raise RuntimeError(f"{ticker}: expected one period ending in {year}: {cols}")
    for label in labels:
        if label in df.index and pd.notna(df.at[label, cols[0]]):
            return float(df.at[label, cols[0]])
    raise RuntimeError(f"{ticker} {year}: none of {labels} reported")


def revenue(ticker: str, year: int) -> float:
    """Total revenue. Yahoo stopped returning it in December 2026, and its Operating
    Revenue is too low for META, so add up gross profit and cost of revenue."""
    gross = value(ticker, "financials", year, "Gross Profit")
    return gross + value(ticker, "financials", year, "Cost Of Revenue")


def crosses(close: pd.Series, short: int, long: int) -> tuple[pd.Series, pd.Series]:
    s, lg = close.rolling(short).mean(), close.rolling(long).mean()
    up = (s > lg) & (s.shift(1) <= lg.shift(1))
    down = (s < lg) & (s.shift(1) >= lg.shift(1))
    return up, down


def backtest(ticker: str, short: int, long: int, start: str, end: str) -> dict:
    """Cash-and-shares simulation: act on a cross at the next bar's open."""
    df = bars(ticker, str(pd.Timestamp(start) - pd.Timedelta(days=700))[:10], end)
    up, down = (s.to_numpy() for s in crosses(df["Close"], short, long))
    opens, closes = df["Open"].to_numpy(), df["Close"].to_numpy()
    cash, shares, curve = 1.0, 0.0, []
    for i in range(int((df.index < start).sum()), len(df)):
        if shares == 0 and up[i - 1]:
            cash, shares = 0.0, cash * (1 - COST) / opens[i]
        elif shares > 0 and down[i - 1]:
            cash, shares = shares * opens[i] * (1 - COST), 0.0
        curve.append(cash + shares * closes[i])
    equity = np.array(curve)
    peak = np.maximum.accumulate(np.r_[1.0, equity])[1:]
    return {
        "return_pct": float(equity[-1] - 1) * 100,
        "max_drawdown_pct": float(-(equity / peak - 1).min()) * 100,
    }


def rsi_peak(ticker: str, year: int) -> tuple[str, float, float]:
    """(date, highest, second highest) 14-day Wilder RSI in `year`."""
    delta = bars(ticker, f"{year - 3}-01-01", f"{year + 1}-01-01")["Close"].diff()
    gain = delta.clip(lower=0).fillna(0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta).clip(lower=0).fillna(0.0).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    top = rsi[rsi.index >= f"{year}-01-01"].nlargest(2)
    return str(top.index[0].date()), float(top.iloc[0]), float(top.iloc[1])


def best(values: dict[str, float], dp: int, largest: bool = True) -> Result:
    """'TICKER:VALUE' for the largest (or smallest) value."""
    ranked = sorted(values.items(), key=lambda kv: kv[1], reverse=largest)
    (winner, top), (_, second) = ranked[0], ranked[1]
    warnings = []
    if abs(top - second) < 5 * 10**-dp:
        warnings.append(f"close comparison: {ranked[:2]}")
    scaled = top * 10**dp
    if abs(scaled - math.floor(scaled) - 0.5) < 0.05:
        warnings.append(f"{winner}={top} is near a rounding boundary")
    return Result(
        f"{winner}:{top:.{dp}f}", {k: round(v, 4) for k, v in values.items()}, warnings
    )


# --------------------------------------------------------------- questions


def q1() -> Result:
    def growth(t: str) -> float:
        old = dividends(t, "2022-01-01", "2022-12-31")
        return (dividends(t, "2024-01-01", "2024-12-31") / old - 1) * 100

    return best(each(growth, ["KO", "PEP", "PG", "JNJ", "MCD", "WMT"]), 1)


def q2() -> Result:
    def count(t: str) -> int:
        up, _ = crosses(bars(t, "2022-06-01", "2026-01-01")["Close"], 20, 50)
        return int(up[up.index >= "2023-01-01"].sum())

    counts = each(count, ["AAPL", "MSFT", "AMZN", "GOOGL", "META", "NVDA"])
    return Result(str(sum(counts.values())), counts)


def q3() -> Result:
    runs = each(
        lambda t: backtest(t, 50, 200, "2020-01-01", "2025-01-01"),
        ["AMZN", "TSLA", "NFLX", "AMD"],
    )
    return best({t: r["return_pct"] for t, r in runs.items()}, 0)


def q4() -> Result:
    runs = each(
        lambda t: backtest(t, 20, 100, "2021-01-01", "2026-01-01"),
        ["AMZN", "TSLA", "NFLX", "AMD", "BRK-B"],
    )
    return best({t: r["max_drawdown_pct"] for t, r in runs.items()}, 1, largest=False)


def q5() -> Result:
    peaks = each(lambda t: rsi_peak(t, 2024), ["AMZN", "TSLA", "NFLX", "AMD", "BRK-B"])
    winner = max(peaks, key=lambda t: peaks[t][1])
    day, top, second = peaks[winner]
    warnings = [f"close days: {top}, {second}"] if top - second < 0.02 else []
    return Result(f"{winner}:{day}", peaks, warnings)


def q6() -> Result:
    def roa(t: str) -> float | None:
        if value(t, "balance_sheet", 2025, "Stockholders Equity") >= 0:
            return None
        assets = value(t, "balance_sheet", 2025, "Total Assets")
        return value(t, "financials", 2025, "Net Income") / assets * 100

    found = each(roa, ["SBUX", "MCD", "BKNG", "LOW", "YUM", "HD", "ORLY"])
    return best({t: v for t, v in found.items() if v is not None}, 1)


def q7() -> Result:
    def margin(t: str, year: int) -> float:
        ocf = value(t, "cashflow", year, "Operating Cash Flow")
        capex = value(t, "cashflow", year, "Capital Expenditure")
        return (ocf - abs(capex)) / revenue(t, year) * 100

    return best(
        each(
            lambda t: margin(t, 2025) - margin(t, 2024),
            ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA"],
        ),
        1,
        largest=False,
    )


def q8() -> Result:
    def paid(t: str) -> float:
        close = bars(t, "2026-09-25", "2026-10-01")["Close"]
        if close.index[-1] != pd.Timestamp("2026-09-30"):
            raise RuntimeError(f"{t}: last bar {close.index[-1]}")
        return dividends(t, "2026-01-01", "2026-09-30") / close.iloc[-1] * 100

    return best(each(paid, ["KO", "PEP", "PG", "JNJ", "ABBV"]), 2)


def q9() -> Result:
    return best(
        each(
            lambda t: (math.sqrt(revenue(t, 2025) / revenue(t, 2023)) - 1) * 100,
            ["NFLX", "LLY", "AVGO", "COST", "META"],
        ),
        1,
    )


def q10() -> Result:
    def change(t: str) -> float:
        close = bars(t, "2022-01-01", "2023-01-01")["Close"]
        return float(close.iloc[-1] / close.iloc[0] - 1) * 100

    moves = each(change, ["SHOP", "UBER", "AMD", "NFLX", "TSLA", "SNAP"])
    loser = min(moves, key=moves.get)
    day, top, second = rsi_peak(loser, 2023)
    warnings = [f"close days: {top}, {second}"] if top - second < 0.02 else []
    return Result(f"{loser}:{day}", {**moves, "rsi": (day, top, second)}, warnings)


PRIOR_DAYS = (
    "Compute the averages with prior trading days, so they are defined from the first "
    "day of the range."
)
BACKTEST_RULES = (
    "buy at the next day's open after the short average closes above the long one "
    "(having been at or below it the day before), sell at the next day's open after "
    f"the reverse, 5 basis points of cost per trade, long only. {PRIOR_DAYS} Use prices "
    "adjusted for splits but not dividends"
)
QUESTIONS = [
    Question(
        "Compare total dividends per share by ex-date in calendar 2022 and calendar 2024 "
        "for KO, PEP, PG, JNJ, MCD and WMT. Which company raised its total by the largest "
        "percentage, and by how much? Answer in the form TICKER:PERCENT rounded to 1 "
        "decimal, without the % sign, e.g. ABC:12.3.",
        "tearsheet_get_dividends x6",
        q1,
    ),
    Question(
        "Between 2023-01-01 and 2025-12-31, on how many days in total did the 20-day "
        "simple moving average close above the 50-day one after being at or below it the "
        "day before, added up across AAPL, MSFT, AMZN, GOOGL, META and NVDA? "
        f"{PRIOR_DAYS} Use closes adjusted for splits but not dividends. Answer with a "
        "single integer.",
        "tearsheet_backtest_ma_crossover x6 (adjusted=false)",
        q2,
    ),
    Question(
        "Someone traded a 50/200-day simple moving average crossover from 2020-01-01 to "
        f"2024-12-31: {BACKTEST_RULES}. On which of AMZN, TSLA, NFLX and AMD would they "
        "have earned the highest total return, and what was it? Answer in the form "
        "TICKER:PERCENT rounded to the nearest integer, without the % sign, e.g. ABC:123.",
        "tearsheet_backtest_ma_crossover x4",
        q3,
    ),
    Question(
        "For a 20/100-day simple moving average crossover strategy from 2021-01-01 to "
        f"2025-12-31 ({BACKTEST_RULES}), which of AMZN, TSLA, NFLX, AMD and BRK-B had "
        "the smallest maximum drawdown, measured on daily closes, and how large was it? "
        "Answer in the form TICKER:PERCENT as a positive number rounded to 1 decimal, "
        "without the % sign, e.g. ABC:12.3.",
        "tearsheet_backtest_ma_crossover x5",
        q4,
    ),
    Question(
        "Which of AMZN, TSLA, NFLX, AMD and BRK-B reached the most overbought reading in "
        "calendar 2024, judged by the 14-day RSI (Wilder smoothing, warmed up on earlier "
        "history), and on what date? Answer in the form TICKER:YYYY-MM-DD.",
        "tearsheet_calculate_indicator x5",
        q5,
    ),
    Question(
        "Some companies have bought back so much stock that shareholders' equity is "
        "negative. Among SBUX, MCD, BKNG, LOW, YUM, HD and ORLY, consider only those with "
        "negative stockholders' equity at the end of the fiscal year ending in 2025. "
        "Which earned the highest return on period-end total assets that year, and what "
        "was it? Answer in the form TICKER:PERCENT rounded to 1 decimal, without the % "
        "sign, e.g. ABC:12.3.",
        "tearsheet_get_fundamentals x7",
        q6,
    ),
    Question(
        "Heavy investment has squeezed cash generation at some large tech companies. "
        "Define free cash flow margin as (operating cash flow minus capital expenditure) "
        "divided by revenue. Among AAPL, MSFT, GOOGL, AMZN, META and NVDA, whose margin "
        "changed for the worse by the most from the fiscal year ending in 2024 to the one "
        "ending in 2025, and by how many percentage points? Answer in the form "
        "TICKER:CHANGE as a negative number rounded to 1 decimal, e.g. ABC:-1.2.",
        "tearsheet_get_fundamentals x6",
        q7,
    ),
    Question(
        "Add up the dividends per share with ex-dates from 2026-01-01 to 2026-09-30 for "
        "each of KO, PEP, PG, JNJ and ABBV, and divide by that stock's closing price on "
        "2026-09-30 (not adjusted for dividends). Which is highest, and what is it as a "
        "percentage? Answer in the form TICKER:PERCENT rounded to 2 decimals, without the "
        "% sign, e.g. ABC:1.23.",
        "tearsheet_get_dividends x5 + tearsheet_get_price_history (adjusted=false)",
        q8,
    ),
    Question(
        "Among NFLX, LLY, AVGO, COST and META, whose revenue compounded fastest from the "
        "fiscal year ending in 2023 to the fiscal year ending in 2025, and at what annual "
        "rate? Answer in the form TICKER:PERCENT rounded to 1 decimal, without the % "
        "sign, e.g. ABC:12.3.",
        "tearsheet_get_financial_statement x5 + tearsheet_calculate_growth_rates",
        q9,
    ),
    Question(
        "Take whichever of SHOP, UBER, AMD, NFLX, TSLA and SNAP fell the most from its "
        "first to its last close of 2022. On which date in 2023 did that stock's 14-day "
        "RSI (Wilder smoothing, warmed up on earlier history) peak? Answer in the form "
        "TICKER:YYYY-MM-DD.",
        "tearsheet_get_price_history + tearsheet_calculate_indicator",
        q10,
    ),
]


def write_xml(results: list[Result]) -> None:
    lines = [
        "<!-- Generated by evals/ground_truth.py. Do not edit answers by hand. -->",
        "<evaluation>",
    ]
    for n, (q, r) in enumerate(zip(QUESTIONS, results), 1):
        lines += [
            f"  <!-- Q{n}. Expected tools: {q.tools}. -->",
            "  <qa_pair>",
            f"    <question>{escape(q.text)}</question>",
            f"    <answer>{escape(r.answer)}</answer>",
            "  </qa_pair>",
        ]
    XML_PATH.write_text("\n".join([*lines, "</evaluation>"]) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write-xml", action="store_true")
    args = parser.parse_args()
    results, failed = [], False
    for n, q in enumerate(QUESTIONS, 1):
        try:
            r = q.compute()
        except Exception as e:  # report every question, then fail
            print(f"Q{n}: ERROR {e}")
            failed = True
            continue
        results.append(r)
        print(f"Q{n}: {r.answer}    {r.details}")
        for w in r.warnings:
            print(f"    WARNING: {w}")
    if failed:
        return 1
    if args.write_xml:
        write_xml(results)
        print(f"wrote {XML_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
