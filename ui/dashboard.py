"""Graphical monthly report built only from approved ledger rows and decisions."""

from __future__ import annotations

import html
import math
from decimal import Decimal

from core.money import abs_money, cents, money

CATEGORY_LABELS = {
    "dining": "Dining",
    "transport": "Transport",
    "shopping": "Shopping",
    "subscriptions": "Subscriptions",
    "housing": "Housing",
    "groceries": "Groceries",
    "utilities": "Utilities",
    "fees": "Fees",
    "other": "Other",
    "income": "Income",
    "transfer": "Transfer",
}

CATEGORY_COLORS = {
    "dining": "#2f6fed",
    "transport": "#2aa7c9",
    "shopping": "#5b7cfa",
    "subscriptions": "#7c6cf0",
    "housing": "#1d4f91",
    "groceries": "#1f9d6a",
    "utilities": "#d0892f",
    "fees": "#b4533a",
    "other": "#8b95a7",
}


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def month_title(year: int, month: int) -> str:
    names = "January February March April May June July August September October November December".split()
    return f"{names[month - 1]} {year}"


def _pct_change(current: Decimal, prior: Decimal) -> str:
    if prior <= 0:
        return "No prior month to compare"
    delta = ((current - prior) / prior) * Decimal("100")
    direction = "up" if delta > 0 else "down"
    return f"{direction} {cents(abs(delta))}% vs last month"


def render_report_dashboard(
    report: dict,
    entries: list[dict],
    proposals: list[dict],
    trend: list[tuple[str, Decimal]],
    month_form: str,
    selected: str,
) -> str:
    year = int(report["year"])
    month = int(report["month"])
    total = money(report["expense_total"])
    prior = money(report["prior_expense_total"])
    duplicates = [
        row
        for row in proposals
        if row["classification"] == "duplicate"
        and row["status"] in {"approved", "rejected", "pending"}
        and row["occurred_at"].year == year
        and row["occurred_at"].month == month
    ]
    blocked = sum((abs_money(row["amount_base"]) for row in duplicates), Decimal("0"))
    spikes = report.get("spikes") or []
    spike_gap = sum((money(item["current"]) - money(item["previous"]) for item in spikes), Decimal("0"))

    categories = sorted(
        ((name, money(amount)) for name, amount in report["categories"].items()),
        key=lambda item: item[1],
        reverse=True,
    )
    return f"""
    <section class="report-hero">
      <div>
        <p class="eyebrow">Personal receipt and expense report</p>
        <h1>{esc(month_title(year, month))}</h1>
        <p class="hero-meta"><span>Personal ledger</span><span>Monthly, after approval</span></p>
      </div>
      <div class="hero-actions">
        {month_form}
      </div>
    </section>
    <section class="kpis">
      <article class="kpi">
        <span class="kpi-icon blue">HK$</span>
        <div><p>Total confirmed spend</p><strong>HK${esc(report['expense_total'])}</strong><small>{esc(_pct_change(total, prior))}</small></div>
      </article>
      <article class="kpi">
        <span class="kpi-icon green">OK</span>
        <div><p>Overlaps caught</p><strong>{len(duplicates)} item{"s" if len(duplicates) != 1 else ""}</strong><small>HK${esc(cents(blocked))} matched as duplicates</small></div>
      </article>
      <article class="kpi">
        <span class="kpi-icon red">!</span>
        <div><p>Abnormal spikes flagged</p><strong>{len(spikes)} categor{"ies" if len(spikes) != 1 else "y"}</strong><small>HK${esc(cents(spike_gap))} above last month</small></div>
      </article>
      <article class="kpi">
        <span class="kpi-icon navy">Δ</span>
        <div><p>Prior month spend</p><strong>HK${esc(report['prior_expense_total'])}</strong><small>Approved spend last month</small></div>
      </article>
    </section>
    <section class="chart-grid">
      <article class="panel">
        <h2>Expense by category</h2>
        {_category_bars(categories, total)}
      </article>
      <article class="panel donut-panel">
        <h2>Share of spend</h2>
        {_donut(categories, total)}
      </article>
    </section>
    <section class="panel trend-panel">
      <h2>Spending trend</h2>
      {_trend(trend)}
    </section>
    <section class="panel">
      <h2>Flags from this month</h2>
      <div class="flag-grid">
        {_flag_cards(duplicates, blocked, spikes, report)}
      </div>
      <p class="muted">{esc(report['disclaimer'])}</p>
      <p class="downloads">
        <a class="button" href="/expenses/report.md?month={esc(selected)}">Download Markdown packet</a>
        <a class="button secondary" href="/expenses/report.csv?month={esc(selected)}">Download ledger CSV</a>
      </p>
    </section>
    """


def _share_label(amount: Decimal, total: Decimal) -> str:
    if total <= 0:
        return "0%"
    share = (amount / total) * Decimal("100")
    if share < Decimal("0.5"):
        return "<1%"
    return f"{int(share.quantize(Decimal('1')))}%"


def _category_bars(categories: list[tuple[str, Decimal]], total: Decimal) -> str:
    if not categories or total <= 0:
        return "<p class='muted'>No expense categories for this month.</p>"
    peak = max(amount for _, amount in categories)
    rows = []
    for name, amount in categories:
        width = int((amount / peak) * 100) if peak else 0
        color = CATEGORY_COLORS.get(name, "#8b95a7")
        label = CATEGORY_LABELS.get(name, name)
        rows.append(
            f"""<div class="bar-row">
              <span>{esc(label)}</span>
              <div class="bar-track"><i style="width:{max(width, 2) if amount > 0 else 0}%;background:{color}"></i></div>
              <strong>HK${esc(cents(amount))}</strong>
              <small>{esc(_share_label(amount, total))}</small>
            </div>"""
        )
    return f'<div class="bars">{"".join(rows)}</div>'


def _donut(categories: list[tuple[str, Decimal]], total: Decimal) -> str:
    if not categories or total <= 0:
        return "<p class='muted'>Nothing to chart yet.</p>"
    radius = 54
    circ = 2 * math.pi * radius
    offset = 0.0
    rings = []
    legend = []
    for name, amount in categories:
        share = float(amount / total)
        length = share * circ
        color = CATEGORY_COLORS.get(name, "#8b95a7")
        rings.append(
            f'<circle cx="80" cy="80" r="{radius}" fill="none" stroke="{color}" stroke-width="18" '
            f'stroke-dasharray="{length:.2f} {circ - length:.2f}" stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 80 80)"></circle>'
        )
        offset += length
        legend.append(
            f'<li><i style="background:{color}"></i>{esc(CATEGORY_LABELS.get(name, name))} <b>{esc(_share_label(amount, total))}</b></li>'
        )
    return (
        f'<div class="donut-wrap"><svg viewBox="0 0 160 160" role="img" aria-label="Category share">{"".join(rings)}'
        f'<text x="80" y="76" text-anchor="middle" class="donut-total">HK${esc(cents(total))}</text>'
        f'<text x="80" y="94" text-anchor="middle" class="donut-sub">confirmed</text></svg>'
        f'<ul class="legend">{"".join(legend)}</ul></div>'
    )


def _trend(trend: list[tuple[str, Decimal]]) -> str:
    if not trend:
        return "<p class='muted'>No monthly history yet.</p>"
    width, height, pad = 640, 240, 46
    values = [float(amount) for _, amount in trend]
    top = max(values) or 1
    floor = min(values) if values else 0
    span = max(top - floor, top * 0.15, 1)
    low = max(floor - span * 0.35, 0)
    high = top + span * 0.2
    step = (width - pad * 2) / max(len(trend) - 1, 1)
    points = []
    labels = []
    for index, (label, amount) in enumerate(trend):
        x = pad + step * index
        y = height - pad - (((float(amount) - low) / (high - low)) * (height - pad * 2))
        anchor = "start" if index == 0 else "end" if index == len(trend) - 1 else "middle"
        points.append(f"{x:.1f},{y:.1f}")
        labels.append(f'<text x="{x:.1f}" y="{height - 12}" text-anchor="{anchor}">{esc(label)}</text>')
        labels.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5"></circle>')
        label_y = y + 22 if index == 0 else y - 14
        labels.append(
            f'<text x="{x:.1f}" y="{label_y:.1f}" text-anchor="{anchor}" class="trend-value">HK${esc(cents(amount))}</text>'
        )
    polyline = " ".join(points)
    listing = "".join(
        f"<li><span>{esc(label)}</span><strong>HK${esc(cents(amount))}</strong></li>" for label, amount in trend
    )
    return (
        f'<svg class="trend" viewBox="0 0 {width} {height}" role="img" aria-label="Spending trend">'
        f'<polyline points="{polyline}"></polyline>{"".join(labels)}</svg>'
        f'<ul class="trend-list">{listing}</ul>'
    )


def _flag_cards(duplicates: list[dict], blocked: Decimal, spikes: list[dict], report: dict) -> str:
    dup_detail = (
        f"{len(duplicates)} duplicate row(s) were matched and kept out of a second count."
        if duplicates
        else "No duplicate overlaps were recorded for this month."
    )
    if spikes:
        spike_detail = " ".join(
            f"{CATEGORY_LABELS.get(item['category'], item['category'])} rose from HK${item['previous']} to HK${item['current']}."
            for item in spikes
        )
    else:
        spike_detail = "No category jumped by both 50% and HKD 100 versus last month."
    notes = "".join(f"<li>{esc(note)}</li>" for note in report["observations"][:3])
    return f"""
    <article class="flag">
      <h3>Overlaps</h3>
      <p>{esc(dup_detail)}</p>
      <strong>HK${esc(cents(blocked))} matched</strong>
      <p><a href="/ledger">Review ledger</a></p>
    </article>
    <article class="flag warn">
      <h3>Spending spikes</h3>
      <p>{esc(spike_detail)}</p>
      <strong>{len(spikes)} flagged</strong>
    </article>
    <article class="flag note">
      <h3>Month notes</h3>
      <ul>{notes}</ul>
      <a href="/queue">Open approval queue</a>
    </article>
    """
