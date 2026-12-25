from decimal import Decimal
from pathlib import Path

from core.config import SAMPLES_DIR
from core.money import money
from db import repository
from phase2.accounting import apply_activity, period_returns, trajectory
from phase2.graph import decide, start_run
from phase2.parser import parse_brokerage_csv
from phase2.report import build_wealth_report
from phase2.service import DEMO_WEALTH_BASELINE


def setup_module() -> None:
    repository.init_db()
    tenant = repository.get_tenant()
    repository.reset_ledger(str(tenant["id"]), actor="test")


def test_weighted_average_buy_updates_cost_and_quantity():
    opening = [{"symbol": "0700.HK", "quantity": money("100"), "cost_price": money("380"), "currency": "HKD", "kind": "holding", "asset_class": "hk_equity"}]
    activity = [{
        "kind": "trade",
        "side": "buy",
        "occurred_on": __import__("datetime").date(2026, 11, 12),
        "symbol": "0700.HK",
        "quantity": money("50"),
        "amount": money("21500"),
        "fee": money("18"),
        "currency": "HKD",
        "citation": "sample:1",
    }]
    lots, realized = apply_activity(opening, activity)
    assert lots["0700.HK"]["quantity"] == money("150")
    assert lots["0700.HK"]["cost_total"] == money("59518")
    assert realized == money("0")


def test_november_sample_waits_for_approval_and_report_states_assumptions():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    october = start_run([str(SAMPLES_DIR / "wealth" / "2026-10-futu.csv")], actor=DEMO_WEALTH_BASELINE, auto_approve=True)
    assert october["created"]
    november = start_run([str(SAMPLES_DIR / "wealth" / "2026-11-futu.csv")], actor="test")
    pending = repository.list_wealth_pending(tenant_id)
    assert pending, "November brokerage sample should wait for approval"
    assert repository.list_snapshots(tenant_id), "October baseline should already be stored"
    assert len(repository.list_snapshots(tenant_id)) == 1
    decide(str(pending[0]["id"]), "approved", actor="test")
    snapshots = repository.list_snapshots(tenant_id)
    assert len(snapshots) == 2
    holdings = repository.list_holdings(str(snapshots[-1]["id"]))
    tencent = next(row for row in holdings if row["symbol"] == "0700.HK")
    assert money(tencent["quantity"]) == money("150")
    report = build_wealth_report(
        {**snapshots[-1], "external_flow_base": (snapshots[-1].get("payload") or {}).get("external_flow_base") or 0},
        holdings,
        snapshots[0],
        repository.allocation_targets(tenant_id),
    )
    assert report["assumptions"]
    assert "not personalized financial advice" in report["disclaimer"]
    assert Decimal(report["twr"]) != 0
    again = start_run([str(SAMPLES_DIR / "wealth" / "2026-11-futu.csv")], actor="test")
    assert again["skipped"] or not repository.list_wealth_pending(tenant_id)


def test_trajectory_uses_decimal_and_sample_csv_parses():
    statement = parse_brokerage_csv(SAMPLES_DIR / "wealth" / "2026-11-futu.csv")
    assert statement["account"] == "Futu"
    assert statement["as_of"].isoformat() == "2026-11-30"
    assert any(row["kind"] == "trade" for row in statement["activity"])
    points = trajectory(money("100000"), money("500000"), 2, money("1000"), money("0.05"))
    assert points[0]["value"] == money("100000.00")
    assert points[-1]["month"] == 24
    returns = period_returns(money("100"), money("110"), money("0"), 30)
    assert returns["twr"] == money("0.1000")
