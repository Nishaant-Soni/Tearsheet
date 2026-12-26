"""Statement and fundamentals tools end to end on fake statements."""

import pytest
from mcp import Client

import main


async def call(name: str, args: dict):
    async with Client(main.mcp) as client:
        return await client.call_tool(name, args)


@pytest.mark.anyio
@pytest.mark.parametrize("period, n", [("annual", 2), ("quarterly", 4)])
async def test_financial_statement_annual_and_quarterly(acme, period, n):
    r = await call(
        "tearsheet_get_financial_statement",
        {"ticker": "acme", "statement": "income_statement", "period": period},
    )
    assert not r.is_error
    out = r.structured_content
    assert out["currency"] == "USD" and len(out["fiscal_periods"]) == n
    assert out["fiscal_periods"][0]["period_end"] == "2025-06-30"
    assert out["fiscal_periods"][0]["fields"]["revenue"] in (1000.0, 260.0)


@pytest.mark.anyio
async def test_financial_statement_reports_unmapped(acme):
    r = await call(
        "tearsheet_get_financial_statement",
        {"ticker": "ACME", "statement": "balance_sheet"},
    )
    assert r.structured_content["unmapped_labels"] == ["Goodwill"]


@pytest.mark.anyio
async def test_fundamentals_annual_values(acme):
    r = await call("tearsheet_get_fundamentals", {"ticker": "ACME"})
    assert not r.is_error
    out = r.structured_content
    latest = out["periods"][0]["metrics"]
    assert latest["debt_to_equity"] == 0.4  # 800 / 2000
    assert latest["liabilities_to_equity"] == 1.5
    assert latest["free_cash_flow"] == 400.0  # 500 - |-100|
    assert latest["gross_margin"] == 0.6
    assert latest["pe_ratio"] == 20.0  # 40 / 2.0
    assert latest["pb_ratio"] == 2.0  # 4000 / 2000
    assert out["periods"][1]["metrics"]["pe_ratio"] is None
    assert out["as_of_price"]["applies_to_period_end"] == "2025-06-30"
    assert out["inputs_used"]["2025-06-30"]["total_debt"] == 800.0


@pytest.mark.anyio
@pytest.mark.parametrize("period", ["annual", "quarterly"])
async def test_pe_is_trailing_twelve_months_for_both_periods(acme, period):
    acme.info["trailingEps"] = 1.6  # differs from every statement EPS
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "period": period, "metrics": ["net_margin", "pe_ratio"]},
    )
    out = r.structured_content
    assert out["periods"][0]["metrics"] == {"net_margin": 0.2, "pe_ratio": 25.0}
    assert out["inputs_used"]["2025-06-30"]["trailing_eps"] == 1.6
    assert any("trailing-twelve-month" in n for n in out["notes"])


@pytest.mark.anyio
async def test_pe_works_when_yahoo_has_no_statement_eps(acme, fake_yahoo):
    # Since late 2026 Yahoo returns no EPS or diluted share rows.
    df = acme.statements["financials"]
    acme.statements["financials"] = df.drop(["Diluted EPS", "Diluted Average Shares"])
    r = await call("tearsheet_get_fundamentals", {"ticker": "ACME"})
    assert r.structured_content["periods"][0]["metrics"]["pe_ratio"] == 20.0
    assert fake_yahoo.info_calls == ["ACME"]  # currency and EPS share one request


@pytest.mark.anyio
async def test_pe_computed_for_adr_reporting_in_another_currency(acme):
    acme.info["financialCurrency"] = "TWD"
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "metrics": ["pe_ratio", "pb_ratio"]},
    )
    out = r.structured_content
    assert out["periods"][0]["metrics"] == {"pe_ratio": 20.0, "pb_ratio": None}
    assert any(n.startswith("pb_ratio: statements are in TWD") for n in out["notes"])


@pytest.mark.anyio
async def test_fundamentals_skips_unneeded_statements(acme, fake_yahoo):
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": "ACME", "metrics": ["net_margin"]}
    )
    assert r.structured_content["as_of_price"] is None
    assert set(r.structured_content["periods"][0]["metrics"]) == {"net_margin"}


@pytest.mark.anyio
async def test_fundamentals_rejects_unknown_metric(acme):
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "metrics": ["net_profit_margin"]},
    )
    assert r.is_error


@pytest.mark.anyio
async def test_no_statements_is_error(fake_yahoo):
    fake_yahoo.add("SPY", fast_info={"lastPrice": 500.0})
    r = await call("tearsheet_get_fundamentals", {"ticker": "SPY"})
    assert r.is_error and "no annual income statement" in r.content[0].text
    r = await call("tearsheet_get_fundamentals", {"ticker": "ZZZZ"})
    assert r.is_error and "No data found" in r.content[0].text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "metric, info, equity, expected",
    [
        ("pe_ratio", {"trailingEps": None}, 2000.0, "trailing_eps not reported"),
        ("pe_ratio", {"trailingEps": -1.0}, 2000.0, "trailing EPS <= 0"),
        ("pb_ratio", {"financialCurrency": "TWD"}, 2000.0, "statements are in TWD"),
        ("pb_ratio", {}, -10.0, "undefined because"),
        ("roe", {}, -10.0, "undefined because"),
    ],
)
async def test_lone_null_metric_says_why(acme, metric, info, equity, expected):
    acme.info.update(info)
    acme.statements["balance_sheet"].loc["Stockholders Equity"] = equity
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": "ACME", "metrics": [metric]}
    )
    out = r.structured_content
    assert out["periods"] == []
    assert len(out["notes"]) == 1 and out["notes"][0].startswith(metric)
    assert expected in out["notes"][0]


@pytest.mark.anyio
async def test_null_metric_on_a_dropped_period_says_why(acme):
    # The newest balance sheet has no matching income column, so its period is
    # dropped, but it is where pb_ratio would have gone.
    acme.info["financialCurrency"] = "TWD"
    income = acme.statements["financials"]
    acme.statements["financials"] = income.iloc[:, 1:]
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "metrics": ["net_margin", "pb_ratio"]},
    )
    out = r.structured_content
    assert [p["period_end"] for p in out["periods"]] == ["2024-06-30"]
    assert any(n.startswith("pb_ratio: statements are in TWD") for n in out["notes"])


@pytest.mark.anyio
async def test_pb_and_book_value_when_listed_share_is_not_an_ordinary_share(acme):
    # One ADR = 5 ordinary shares: 20 ADRs at 200 is the same 4000 market cap.
    acme.fast_info.update({"lastPrice": 200.0, "shares": 20.0})
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "metrics": ["pb_ratio", "book_value_per_share"]},
    )
    out = r.structured_content
    assert out["periods"][0]["metrics"] == {
        "pb_ratio": 2.0,
        "book_value_per_share": 20.0,
    }
    assert any("not per listed share" in n for n in out["notes"])


@pytest.mark.anyio
async def test_no_share_type_note_for_ordinary_listings(acme):
    r = await call("tearsheet_get_fundamentals", {"ticker": "ACME"})
    assert not any("listed share (" in n for n in r.structured_content["notes"])


@pytest.mark.anyio
async def test_pe_uses_unrounded_eps_for_penny_stocks(acme):
    # At 4 decimals this EPS would be 0.0, and P/E "undefined because EPS <= 0".
    acme.fast_info["lastPrice"] = 0.0005
    acme.info["trailingEps"] = 0.00004
    r = await call(
        "tearsheet_get_fundamentals", {"ticker": "ACME", "metrics": ["pe_ratio"]}
    )
    out = r.structured_content
    (period,) = out["periods"]
    assert period["metrics"]["pe_ratio"] == 12.5
    assert out["inputs_used"][period["period_end"]]["trailing_eps"] == 0.00004


@pytest.mark.anyio
async def test_operating_revenue_is_noted_where_revenue_is_used(acme):
    df = acme.statements["financials"]
    df = df.rename({"Total Revenue": "Operating Revenue"})
    acme.statements["financials"] = df.drop("Gross Profit")  # like a bank

    async def notes(metric):
        r = await call(
            "tearsheet_get_fundamentals", {"ticker": "ACME", "metrics": [metric]}
        )
        return " ".join(r.structured_content["notes"])

    assert "Operating Revenue is used" in await notes("net_margin")
    assert "Operating Revenue" not in await notes("roe")
    r = await call(
        "tearsheet_get_financial_statement",
        {"ticker": "ACME", "statement": "income_statement"},
    )
    assert "Operating Revenue is used" in r.structured_content["notes"][0]
    r = await call(
        "tearsheet_plot_fundamental", {"ticker": "ACME", "metric": "net_margin"}
    )
    assert "Operating Revenue is used" in r.structured_content["summary"]


@pytest.mark.anyio
@pytest.mark.parametrize("reporting, expected", [("GBP", 2.0), ("USD", None)])
async def test_pb_for_listing_priced_in_pence(acme, reporting, expected):
    acme.fast_info.update({"currency": "GBp", "lastPrice": 4000.0, "marketCap": 4e5})
    acme.info["financialCurrency"] = reporting
    r = await call(
        "tearsheet_get_fundamentals",
        {"ticker": "ACME", "metrics": ["pe_ratio", "pb_ratio"]},
    )
    out = r.structured_content
    assert out["periods"][0]["metrics"] == {"pe_ratio": 20.0, "pb_ratio": expected}
    text = "market cap converted from GBp" if expected else "statements are in USD"
    assert any(text in n for n in out["notes"])
