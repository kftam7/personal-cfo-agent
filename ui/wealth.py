"""Wealth report page."""

from __future__ import annotations

import html
from decimal import Decimal

from core.money import cents, money

COLORS = {
    "hk_equity": "#1d4f91",
    "us_equity": "#2f6fed",
    "cash": "#1f9d6a",
    "crypto": "#c47b17",
    "other": "#8b95a7",
}


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def render_wealth_report(report: dict, holdings: list[dict], form: str, target_panel: str = "") -> str:
    allocation_rows = []
    for row in report["allocation"]:
        width = int((money(row["weight"]) * 100).quantize(Decimal("1")))
        color = COLORS.get(row["asset_class"], "#8b95a7")
        allocation_rows.append(
            f"""<div class="bar-row">
              <span>{esc(row['label'])}</span>
              <div class="bar-track"><i style="width:{max(width, 2) if money(row['weight']) > 0 else 0}%;background:{color}"></i></div>
              <strong>{esc(_pct(row['weight']))}</strong>
              <small>target {esc(_pct(row['target_weight']))}</small>
            </div>"""
        )
    holding_rows = "".join(
        "<tr>"
        f"<td>{esc(row.get('account') or report['account'])}</td>"
        f"<td>{esc(row['symbol'])}</td><td>{esc(row['name'])}</td><td>{esc(_qty(row['quantity']))}</td>"
        f"<td>{esc(row['price'])} {esc(row['currency'])}</td><td>{esc(row['cost_price'])}</td>"
        f"<td>HK${esc(cents(row['market_value_base']))}</td>"
        f"<td>HK${esc(cents(money(row['market_value_base']) - money(row['cost_basis_base'])))}</td>"
        "</tr>"
        for row in holdings
    )
    account_rows = "".join(
        f"<tr><td>{esc(row['account'])}</td><td>{esc(row['as_of'])}</td><td>HK${esc(cents(row['market_value_base']))}</td></tr>"
        for row in report.get("accounts") or []
    )
    assumptions = "".join(f"<li>{esc(item)}</li>" for item in report["assumptions"])
    observations = "".join(f"<li>{esc(item)}</li>" for item in report["observations"])
    scenario_cards = "".join(
        f"<article class='flag'><h3>{esc(path['label'])}</h3><p>Annual return {esc(_pct(path['annual_return']))}</p>"
        f"<strong>HK${esc(path['ending'])}</strong></article>"
        for path in report["scenarios"]
    )
    return f"""
    <section class="report-hero">
      <div>
        <p class="eyebrow">Wealth and investment report</p>
        <h1>{esc(report['as_of'])}</h1>
        <p class="hero-meta"><span>{esc(report['account'])}</span><span>Approved snapshot</span></p>
      </div>
      <div class="hero-actions">{form}</div>
    </section>
    {target_panel}
    <section class="kpis">
      <article class="kpi"><span class="kpi-icon blue">HK$</span><div><p>Market value</p><strong>HK${esc(report['market_value_base'])}</strong><small>Prior snapshot HK${esc(report['prior_market_value_base'])}</small></div></article>
      <article class="kpi"><span class="kpi-icon green">P&amp;L</span><div><p>Unrealized P&amp;L</p><strong>HK${esc(report['unrealized_pnl_base'])}</strong><small>Realized HK${esc(report['realized_pnl_base'])}</small></div></article>
      <article class="kpi"><span class="kpi-icon navy">TWR</span><div><p>Time-weighted return</p><strong>{esc(_pct(report['twr']))}</strong><small>Money-weighted {esc(_pct(report['mwr']))}</small></div></article>
      <article class="kpi"><span class="kpi-icon red">Cash</span><div><p>Cash</p><strong>HK${esc(report['cash_base'])}</strong><small>Included in market value</small></div></article>
    </section>
    <section class="chart-grid">
      <article class="panel">
        <h2>Allocation versus target</h2>
        <div class="bars">{''.join(allocation_rows)}</div>
      </article>
      <article class="panel">
        <h2>Scenario paths</h2>
        {_trajectory_svg(report)}
      </article>
    </section>
    <section class="panel">
      <h2>Accounts</h2>
      <table><thead><tr><th>Account</th><th>Statement date</th><th>Market value</th></tr></thead>
      <tbody>{account_rows}</tbody></table>
    </section>
    <section class="panel">
      <h2>Holdings</h2>
      <table><thead><tr><th>Account</th><th>Symbol</th><th>Name</th><th>Quantity</th><th>Price</th><th>Cost</th><th>Value</th><th>Unrealized</th></tr></thead>
      <tbody>{holding_rows}</tbody></table>
    </section>
    <section class="panel">
      <h2>Target trajectory</h2>
      <div class="flag-grid">{scenario_cards}</div>
      <h3>Assumptions</h3>
      <ul>{assumptions}</ul>
      <h3>Observations</h3>
      <ul>{observations}</ul>
      <p class="muted">{esc(report['disclaimer'])}</p>
      <p class="downloads">
        <a class="button" href="/wealth/report.md">Download Markdown packet</a>
        <a class="button secondary" href="/wealth/report.csv">Download holdings CSV</a>
      </p>
    </section>
    """


def _qty(value: object) -> str:
    quantity = money(value)
    if quantity == quantity.to_integral():
        return str(quantity.quantize(Decimal("1")))
    return str(quantity)


def _pct(value: object) -> str:
    return f"{(money(value) * Decimal('100')).quantize(Decimal('0.01'))}%"


def _trajectory_svg(report: dict) -> str:
    series = []
    colors = {"Downside": "#d64545", "Base": "#2f6fed", "Upside": "#148a5b"}
    values = [money(point["value"]) for path in report["scenarios"] for point in path["points"]]
    target = money(report["target_value"])
    top = max(values + [target]) or money("1")
    width, height, pad = 640, 240, 36
    for path in report["scenarios"]:
        points = []
        count = max(len(path["points"]) - 1, 1)
        for index, point in enumerate(path["points"]):
            x = pad + (width - pad * 2) * index / count
            y = height - pad - (float(money(point["value"]) / top) * (height - pad * 2))
            points.append(f"{x:.1f},{y:.1f}")
        series.append(
            f'<polyline points="{" ".join(points)}" fill="none" stroke="{colors.get(path["label"], "#2f6fed")}" stroke-width="3"></polyline>'
        )
    target_y = height - pad - (float(target / top) * (height - pad * 2))
    legend = " · ".join(f"{path['label']} HK${path['ending']}" for path in report["scenarios"])
    return (
        f'<svg class="wealth-trend" viewBox="0 0 {width} {height}" role="img" aria-label="Scenario paths">'
        f'<line x1="{pad}" y1="{target_y:.1f}" x2="{width - pad}" y2="{target_y:.1f}" stroke="#8b95a7" stroke-dasharray="4 4"></line>'
        f'{"".join(series)}</svg>'
        f'<p class="muted">Dashed line is the HKD {esc(report["target_value"])} target. {esc(legend)}</p>'
    )
