"""Financial ratios as pure functions over canonical statement fields.

Each function takes a mapping of canonical field -> value (see
tearsheet/data/fundamentals.py) and returns a Ratio: the value (or None when an
input is missing or a denominator is zero), the inputs used, and an optional note.
Margins and returns are fractions: 0.25 means 25%.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

Fields = Mapping[str, float | None]


@dataclass(frozen=True)
class Ratio:
    value: float | None
    inputs: dict[str, float | None]
    notes: list[str] = field(default_factory=list)
    # note text -> the figure it refers to, shown as one range across periods
    note_values: dict[str, float] = field(default_factory=dict)


def compact(value: float) -> str:
    """-8,096,600,000 -> -8.1B; small figures keep thousands separators."""
    for divisor, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(value) >= divisor:
            return f"{value / divisor:.1f}{suffix}"
    return f"{value:,.0f}"


def _div(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den == 0:
        return None
    return num / den


def _pick(f: Fields, *names: str) -> dict[str, float | None]:
    return {n: f.get(n) for n in names}


def _simple(numerator: str, denominator: str) -> Callable[[Fields], Ratio]:
    def ratio(f: Fields) -> Ratio:
        inputs = _pick(f, numerator, denominator)
        return Ratio(_div(inputs[numerator], inputs[denominator]), inputs)

    return ratio


def gross_margin(f: Fields) -> Ratio:
    if f.get("gross_profit") is not None:
        inputs = _pick(f, "gross_profit", "revenue")
        return Ratio(_div(inputs["gross_profit"], inputs["revenue"]), inputs)
    inputs = _pick(f, "revenue", "cost_of_revenue")
    rev, cor = inputs["revenue"], inputs["cost_of_revenue"]
    value = _div(rev - cor, rev) if rev is not None and cor is not None else None
    return Ratio(
        value,
        inputs,
        ["gross_margin computed as (revenue - cost_of_revenue) / revenue."]
        if value is not None
        else [],
    )


def ebitda(f: Fields) -> Ratio:
    if f.get("ebitda") is not None:
        return Ratio(f["ebitda"], _pick(f, "ebitda"))
    inputs = _pick(f, "operating_income", "depreciation_and_amortization")
    oi, da = inputs["operating_income"], inputs["depreciation_and_amortization"]
    value = oi + da if oi is not None and da is not None else None
    return Ratio(
        value,
        inputs,
        ["ebitda computed as operating_income + depreciation_and_amortization."]
        if value is not None
        else [],
    )


def quick_ratio(f: Fields) -> Ratio:
    inputs = _pick(f, "current_assets", "inventory", "current_liabilities")
    ca, inv, cl = (
        inputs["current_assets"],
        inputs["inventory"],
        inputs["current_liabilities"],
    )
    notes = []
    if inv is None and ca is not None:
        inv = 0.0
        notes.append("quick_ratio: inventory not reported, treated as 0.")
    value = _div(ca - inv, cl) if ca is not None and inv is not None else None
    return Ratio(value, inputs, notes)


def free_cash_flow(f: Fields) -> Ratio:
    """operating_cash_flow - |capital_expenditure|. yfinance reports capex as negative."""
    inputs = _pick(f, "operating_cash_flow", "capital_expenditure", "free_cash_flow")
    ocf, capex, reported = (
        inputs["operating_cash_flow"],
        inputs["capital_expenditure"],
        inputs["free_cash_flow"],
    )
    if ocf is None or capex is None:
        if reported is not None:
            return Ratio(
                reported,
                inputs,
                ["free_cash_flow: capex or OCF missing, used reported value."],
            )
        return Ratio(None, inputs)
    value = ocf - abs(capex)
    notes = []
    if reported is not None and abs(reported - value) > 0.01 * max(abs(value), 1.0):
        notes.append(
            f"free_cash_flow: computed {value:,.0f} differs from reported {reported:,.0f}."
        )
    return Ratio(value, inputs, notes)


def fcf_margin(f: Fields) -> Ratio:
    fcf = free_cash_flow(f)
    inputs = {**fcf.inputs, "revenue": f.get("revenue")}
    return Ratio(_div(fcf.value, inputs["revenue"]), inputs, fcf.notes)


# Ratios with equity in the denominator flip sign when equity is negative (common
# after large buybacks, e.g. SBUX, MCD, BKNG), which reads as a loss or as negative
# leverage. They are left undefined instead.
NEGATIVE_EQUITY_METRICS = ("roe", "debt_to_equity", "liabilities_to_equity")


def _over_equity(numerator: str, metric: str) -> Callable[[Fields], Ratio]:
    def ratio(f: Fields) -> Ratio:
        inputs = _pick(f, numerator, "stockholders_equity")
        equity = inputs["stockholders_equity"]
        if equity is not None and equity <= 0:
            text = (
                f"{metric}: undefined because stockholders' equity is zero or negative."
            )
            return Ratio(None, inputs, [text], {text: equity})
        return Ratio(_div(inputs[numerator], equity), inputs)

    return ratio


def book_value_per_share(f: Fields) -> Ratio:
    """Kept when negative: it is a factual figure, unlike the ratios above."""
    r = _simple("stockholders_equity", "shares_outstanding")(f)
    if r.value is not None and r.value < 0:
        notes = [
            "book_value_per_share is negative because stockholders' equity is negative."
        ]
        return Ratio(r.value, r.inputs, notes)
    return r


STATEMENT_METRICS: dict[str, Callable[[Fields], Ratio]] = {
    "gross_margin": gross_margin,
    "operating_margin": _simple("operating_income", "revenue"),
    "net_margin": _simple("net_income", "revenue"),
    "ebitda": ebitda,
    "debt_to_equity": _over_equity("total_debt", "debt_to_equity"),
    "liabilities_to_equity": _over_equity("total_liabilities", "liabilities_to_equity"),
    "current_ratio": _simple("current_assets", "current_liabilities"),
    "quick_ratio": quick_ratio,
    "free_cash_flow": free_cash_flow,
    "fcf_margin": fcf_margin,
    "operating_cash_flow_margin": _simple("operating_cash_flow", "revenue"),
    "roe": _over_equity("net_income", "roe"),
    "roa": _simple("net_income", "total_assets"),
    "book_value_per_share": book_value_per_share,
}

# Canonical fields each metric may read, used to decide which statements to fetch.
METRIC_FIELDS: dict[str, tuple[str, ...]] = {
    "gross_margin": ("gross_profit", "revenue", "cost_of_revenue"),
    "operating_margin": ("operating_income", "revenue"),
    "net_margin": ("net_income", "revenue"),
    "ebitda": ("ebitda", "operating_income", "depreciation_and_amortization"),
    "debt_to_equity": ("total_debt", "stockholders_equity"),
    "liabilities_to_equity": ("total_liabilities", "stockholders_equity"),
    "current_ratio": ("current_assets", "current_liabilities"),
    "quick_ratio": ("current_assets", "inventory", "current_liabilities"),
    "free_cash_flow": ("operating_cash_flow", "capital_expenditure", "free_cash_flow"),
    "fcf_margin": (
        "operating_cash_flow",
        "capital_expenditure",
        "free_cash_flow",
        "revenue",
    ),
    "operating_cash_flow_margin": ("operating_cash_flow", "revenue"),
    "roe": ("net_income", "stockholders_equity"),
    "roa": ("net_income", "total_assets"),
    "book_value_per_share": ("stockholders_equity", "shares_outstanding"),
    "pe_ratio": (),  # price and trailing EPS, no statement
    "pb_ratio": ("stockholders_equity",),
    "dividend_yield": (),
}

MARKET_METRICS = ("pe_ratio", "pb_ratio", "dividend_yield")

# How each metric's value reads: percent (fraction shown as %), multiple (x times),
# amount (reporting currency) or per_share (currency per share).
METRIC_UNITS: dict[str, str] = {
    "gross_margin": "percent",
    "operating_margin": "percent",
    "net_margin": "percent",
    "fcf_margin": "percent",
    "operating_cash_flow_margin": "percent",
    "roe": "percent",
    "roa": "percent",
    "dividend_yield": "percent",
    "debt_to_equity": "multiple",
    "liabilities_to_equity": "multiple",
    "current_ratio": "multiple",
    "quick_ratio": "multiple",
    "pe_ratio": "multiple",
    "pb_ratio": "multiple",
    "ebitda": "amount",
    "free_cash_flow": "amount",
    "book_value_per_share": "per_share",
}
ALL_METRICS = tuple(STATEMENT_METRICS) + MARKET_METRICS


# ------------------------------------------------- market-based (latest only)


# Yahoo quotes these listings (and their market cap) in hundredths of the currency but
# reports EPS and statements in whole units: BP.L is 561.7 pence, EPS 0.42 pounds.
MINOR_UNITS = {"GBp": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


def pe_ratio(
    price: float | None, trailing_eps: float | None, price_currency: str | None = None
) -> Ratio:
    """Price / trailing-twelve-month EPS, both per listed share."""
    inputs = {"price": price, "trailing_eps": trailing_eps}
    if trailing_eps is not None and trailing_eps <= 0:
        return Ratio(None, inputs, ["pe_ratio: undefined because trailing EPS <= 0."])
    notes = []
    if price is not None and trailing_eps is not None:
        notes.append("pe_ratio uses trailing-twelve-month EPS per listed share.")
        if major := MINOR_UNITS.get(price_currency or ""):
            price = price / 100
            notes.append(
                f"pe_ratio: price converted from {price_currency} to {major} (1/100) "
                "to match EPS."
            )
    return Ratio(_div(price, trailing_eps), inputs, notes)


def pb_ratio(
    market_cap: float | None, f: Fields, price_currency: str | None = None
) -> Ratio:
    """Market cap / equity. Price / book value per share would mix share types: the
    price is per listed share, but statements count ordinary shares, which differ for
    ADRs (BP: 6 per ADR) and share classes (BRK-B: 1,500 per Class A share)."""
    inputs = {"market_cap": market_cap, **_pick(f, "stockholders_equity")}
    equity = inputs["stockholders_equity"]
    if equity is not None and equity <= 0:
        text = "pb_ratio: undefined because stockholders' equity is zero or negative."
        return Ratio(None, inputs, [text], {text: equity})
    notes = []
    major = MINOR_UNITS.get(price_currency or "")
    if major and market_cap is not None and equity is not None:
        market_cap = market_cap / 100
        notes.append(
            f"pb_ratio: market cap converted from {price_currency} to {major} (1/100) "
            "to match equity."
        )
    return Ratio(_div(market_cap, equity), inputs, notes)


# Statement and listed share counts further apart than this are different share types,
# not buybacks or issuance since the balance sheet date.
SHARE_TYPE_FACTOR = 1.5


def share_type_note(f: Fields, listed_shares: float | None) -> str | None:
    """Why book_value_per_share cannot be compared with the price, if it cannot."""
    shares = f.get("shares_outstanding")
    if not shares or not listed_shares:
        return None
    if 1 / SHARE_TYPE_FACTOR < shares / listed_shares < SHARE_TYPE_FACTOR:
        return None
    return (
        f"book_value_per_share is per share as counted in the statements "
        f"({compact(shares)}), not per listed share ({compact(listed_shares)} "
        "equivalent; e.g. an ADR or another share class), so do not compare it with "
        "the price. pb_ratio is not affected."
    )


def dividend_yield(price: float | None, ttm_dividends: float | None) -> Ratio:
    inputs = {"price": price, "ttm_dividends_per_share": ttm_dividends}
    return Ratio(_div(ttm_dividends, price), inputs)


# ------------------------------------------------------------- assembly

CURRENCY_METRICS = {"ebitda", "free_cash_flow"}


@dataclass(frozen=True)
class MarketInputs:
    price: float | None
    ttm_dividends: float | None
    currency_mismatch: str | None  # message when quote and reporting currency differ
    trailing_eps: float | None = None  # TTM, per listed share
    price_currency: str | None = None
    market_cap: float | None = None
    listed_shares: float | None = None  # all classes, in listed-share equivalents


@dataclass
class FundamentalsTable:
    periods: list[tuple[str, dict[str, float | None]]]  # newest first
    inputs_used: dict[str, dict[str, float | None]]
    note_periods: dict[str, list[str]]  # note text -> period ends it applies to
    applies_to: dict[str, str] = field(default_factory=dict)  # market metric -> period
    # note text -> {period end: figure}, rendered as "(min to max)" for kept periods
    note_values: dict[str, dict[str, float]] = field(default_factory=dict)

    @property
    def notes(self) -> list[str]:
        return self.notes_for({end for end, _ in self.periods})

    def notes_for(self, keep: set[str]) -> list[str]:
        """Notes for the periods in `keep`, naming periods unless all of them apply."""
        out = []
        for text, ends in self.note_periods.items():
            kept = [e for e in ends if e in keep]
            if not kept:
                continue
            named = all(e in text for e in kept)  # the note already says which period
            values = [v for e, v in self.note_values.get(text, {}).items() if e in kept]
            if values:
                lo, hi = min(values), max(values)
                span = compact(lo) if lo == hi else f"{compact(lo)} to {compact(hi)}"
                text = f"{text.removesuffix('.')} ({span})."
            out.append(
                text
                if named or len(kept) == len(keep)
                else f"{text} (periods: {', '.join(kept)})"
            )
        return out


def _newest(
    periods: list[tuple[str, Fields]],
    has_inputs: Callable[[Fields], bool],
    reported: Callable[[str], bool],
) -> tuple[int | None, bool]:
    """(index, fully reported) of the newest period with the inputs, preferring periods
    whose statement is fully reported; falls back to any period with the inputs."""
    candidates = [i for i, (_, f) in enumerate(periods) if has_inputs(f)]
    full = [i for i in candidates if reported(periods[i][0])]
    if full:
        return full[0], True
    return (candidates[0], False) if candidates else (None, False)


def compute_fundamentals(
    periods: list[tuple[str, Fields]],
    metrics: list[str],
    market: MarketInputs | None,
    fully_reported: Mapping[str, set[str]] | None = None,
) -> FundamentalsTable:
    """Evaluate `metrics` for every period.

    Each market metric fills one period: pb_ratio the newest with equity,
    pe_ratio and dividend_yield (trailing twelve months) the newest period. A
    balance sheet that is only partly reported is skipped unless nothing else has the
    inputs.
    `fully_reported` maps period end -> statements that fully reported it; None
    treats every period as fully reported.
    """
    note_periods: dict[str, list[str]] = {}
    note_values: dict[str, dict[str, float]] = {}
    rows: list[tuple[str, dict[str, float | None]]] = []
    inputs_used: dict[str, dict[str, float | None]] = {}

    def note(text: str, period_end: str) -> None:
        ends = note_periods.setdefault(text, [])
        if period_end not in ends:
            ends.append(period_end)

    def reported(statement: str) -> Callable[[str], bool]:
        if fully_reported is None:
            return lambda end: True
        return lambda end: statement in fully_reported.get(end, set())

    targets: dict[str, int] = {}
    if market is not None and periods:
        pb_index, pb_full = _newest(
            periods,
            lambda f: f.get("stockholders_equity") is not None,
            reported("balance_sheet"),
        )
        targets = {
            "pe_ratio": 0,
            "pb_ratio": pb_index if pb_index is not None else 0,
            "dividend_yield": 0,
        }
        if pb_index is not None and "pb_ratio" in metrics:
            if not pb_full:
                note(
                    f"pb_ratio uses {periods[pb_index][0]}, whose balance sheet is only "
                    "partly reported; no fully reported period has equity.",
                    periods[pb_index][0],
                )
            elif pb_index:
                note(
                    f"pb_ratio uses {periods[pb_index][0]}, the newest fully reported "
                    "period with stockholders' equity.",
                    periods[pb_index][0],
                )

    for i, (period_end, f) in enumerate(periods):
        values: dict[str, float | None] = {}
        used: dict[str, float | None] = {}
        for m in metrics:
            if m in STATEMENT_METRICS:
                r = STATEMENT_METRICS[m](f)
            elif market is None or targets.get(m) != i:
                values[m] = None
                continue
            elif market.currency_mismatch and m == "pb_ratio":
                values[m] = None
                note(market.currency_mismatch, period_end)
                continue
            elif m == "pe_ratio":
                r = pe_ratio(market.price, market.trailing_eps, market.price_currency)
            elif m == "pb_ratio":
                r = pb_ratio(market.market_cap, f, market.price_currency)
            else:
                r = dividend_yield(market.price, market.ttm_dividends)
            values[m] = r.value
            used.update(r.inputs)
            if (
                m == "book_value_per_share"
                and market is not None
                and i == targets["pb_ratio"]  # the newest balance sheet
                and (text := share_type_note(f, market.listed_shares))
            ):
                note(text, period_end)
            for text in r.notes:
                note(text, period_end)
            for text, value in r.note_values.items():
                note_values.setdefault(text, {})[period_end] = value
            missing = [k for k, v in r.inputs.items() if v is None]
            if r.value is None and not r.notes:
                why = (
                    f"{', '.join(missing)} not reported"
                    if missing
                    else "its denominator is zero"
                )
                note(f"{m}: null because {why}.", period_end)
        rows.append((period_end, values))
        inputs_used[period_end] = used

    applies_to = {
        m: periods[targets[m]][0] for m in metrics if m in targets and periods
    }
    return FundamentalsTable(rows, inputs_used, note_periods, applies_to, note_values)
