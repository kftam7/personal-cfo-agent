"""Wealth report built only from approved snapshots."""

from __future__ import annotations

from decimal import Decimal

from core.money import cents, money
from wealth.accounting import ASSET_LABELS, allocation, period_returns, trajectory

DISCLAIMER = (
    "These notes are observations from approved snapshots and stated scenario assumptions. "
    "They are not personalized financial advice."
)

DEFAULT_TARGET = money("500000")
DEFAULT_YEARS = 15
DEFAULT_CONTRIBUTION = money("3000")
SCENARIOS = (
    ("Downside", money("0.01")),
    ("Base", money("0.05")),
    ("Upside", money("0.08")),
)


def build_wealth_report(
    snapshot: dict,
    holdings: list[dict],
    prior: dict | None,
    targets: dict[str, Decimal],
    target_value: Decimal = DEFAULT_TARGET,
    years: int = DEFAULT_YEARS,
    contribution: Decimal = DEFAULT_CONTRIBUTION,
) -> dict:
    weights = allocation(holdings, targets)
    returns = {"twr": money("0"), "mwr": money("0"), "external_flow": money("0")}
    if prior:
        days = max((snapshot["as_of"] - prior["as_of"]).days, 1)
        returns = period_returns(
            money(prior["market_value_base"]),
            money(snapshot["market_value_base"]),
            money(snapshot.get("external_flow_base") or 0),
            days,
        )
    paths = []
    for label, annual in SCENARIOS:
        points = trajectory(money(snapshot["market_value_base"]), target_value, years, contribution, annual)
        paths.append({"label": label, "annual_return": annual, "points": points, "ending": points[-1]["value"]})
    observations = _observations(snapshot, weights, paths, target_value, years, contribution)
    body = {
        "as_of": snapshot["as_of"].isoformat(),
        "account": snapshot["account"],
        "market_value_base": str(cents(snapshot["market_value_base"])),
        "cost_basis_base": str(cents(snapshot["cost_basis_base"])),
        "cash_base": str(cents(snapshot["cash_base"])),
        "realized_pnl_base": str(cents(snapshot["realized_pnl_base"])),
        "unrealized_pnl_base": str(cents(snapshot["unrealized_pnl_base"])),
        "prior_market_value_base": str(cents(prior["market_value_base"])) if prior else "0.00",
        "twr": str(returns["twr"]),
        "mwr": str(returns["mwr"]),
        "allocation": [
            {
                **row,
                "market_value_base": str(row["market_value_base"]),
                "weight": str(row["weight"]),
                "target_weight": str(row["target_weight"]),
                "drift": str(row["drift"]),
            }
            for row in weights
        ],
        "scenarios": [
            {
                "label": path["label"],
                "annual_return": str(path["annual_return"]),
                "ending": str(path["ending"]),
                "points": [{"month": point["month"], "value": str(point["value"])} for point in path["points"]],
            }
            for path in paths
        ],
        "target_value": str(cents(target_value)),
        "years": years,
        "monthly_contribution": str(cents(contribution)),
        "observations": observations,
        "disclaimer": DISCLAIMER,
        "assumptions": [
            f"Target wealth is HKD {cents(target_value)} in {years} years.",
            f"Each path adds HKD {cents(contribution)} at the end of every month.",
            "Downside, base, and upside annual returns are 1%, 5%, and 8%.",
            "Returns compound monthly. The bands are scenario ranges, not a predicted result.",
        ],
    }
    body["markdown"] = render_markdown(body, holdings)
    return body


def render_markdown(body: dict, holdings: list[dict]) -> str:
    lines = [
        f"# Wealth report {body['as_of']}",
        "",
        f"Account: {body['account']}",
        f"Market value: HKD {body['market_value_base']}",
        f"Unrealized P&L: HKD {body['unrealized_pnl_base']}",
        f"Time-weighted return: {body['twr']}",
        f"Money-weighted return: {body['mwr']}",
        "",
        "## Holdings",
    ]
    for row in holdings:
        lines.append(
            f"- {row.get('account') or body['account']} {row['symbol']} {row['name']}: {row['quantity']} at {row['price']} {row['currency']}, "
            f"HKD {cents(row['market_value_base'])}"
        )
    lines.extend(["", "## Allocation"])
    for row in body["allocation"]:
        lines.append(
            f"- {row['label']}: {row['weight']} versus target {row['target_weight']}"
        )
    lines.extend(["", "## Scenario paths"])
    for path in body["scenarios"]:
        lines.append(f"- {path['label']} at {path['annual_return']}: HKD {path['ending']}")
    lines.extend(["", "## Assumptions"])
    lines.extend(f"- {item}" for item in body["assumptions"])
    lines.extend(["", "## Observations"])
    lines.extend(f"- {item}" for item in body["observations"])
    lines.extend(["", body["disclaimer"], ""])
    return "\n".join(lines)


def _observations(snapshot, weights, paths, target_value, years, contribution) -> list[str]:
    notes = [
        f"Approved market value on {snapshot['as_of'].isoformat()} is HKD {cents(snapshot['market_value_base'])}.",
        f"Unrealized P&L on securities is HKD {cents(snapshot['unrealized_pnl_base'])}.",
    ]
    drifted = max(weights, key=lambda row: abs(money(row["drift"])), default=None)
    if drifted and money(drifted["drift"]) != 0:
        direction = "above" if money(drifted["drift"]) > 0 else "below"
        notes.append(
            f"{drifted['label']} is {abs(money(drifted['drift']))} {direction} its target weight."
        )
    base = next(path for path in paths if path["label"] == "Base")
    ending = money(base["ending"])
    if ending < money(target_value):
        notes.append(
            f"Under the base assumption, the path ends at HKD {cents(ending)}, "
            f"which is HKD {cents(money(target_value) - ending)} short of the stated target after {years} years."
        )
    else:
        notes.append(
            f"Under the base assumption, the path ends at HKD {cents(ending)}, at or above the stated target."
        )
    notes.append(
        f"The observation plan is to keep the stated monthly addition of HKD {cents(contribution)} visible "
        "against these three paths and to review allocation drift after the next approved snapshot."
    )
    return notes
