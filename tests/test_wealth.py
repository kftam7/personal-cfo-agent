import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from core.config import SAMPLES_DIR
from core.money import money
from db import repository
from wealth.accounting import apply_activity, period_returns, trajectory
from wealth.graph import decide_wealth_proposal, start_wealth_review
from wealth.parser import parse_brokerage_csv
from wealth.report import build_wealth_report
from wealth.service import DEMO_WEALTH_BASELINE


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


def test_wealth_upload_reuses_a_file_expenses_already_stored():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    repository.reset_ledger(tenant_id, actor="test")
    sample = SAMPLES_DIR / "wealth" / "2026-10-futu.csv"
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()
    with repository.connect() as conn:
        source = repository.insert_source_file(
            conn, tenant_id, sample.name, "generic", digest, sample.stat().st_size, "parsed"
        )
        run = repository.create_run(tenant_id, {})
        conn.execute(
            """
            INSERT INTO proposals (
                tenant_id, run_id, source_file_id, source_kind, source_row_key, occurred_at,
                merchant_raw, merchant_normalized, description, amount, currency,
                fx_rate, fx_source, fx_source_date, amount_base, category, account,
                direction, classification, classification_reason, confidence, citation,
                extractor, status, flags, raw
            ) VALUES (
                %s, %s, %s, 'generic', 'shared-file', %s,
                'statement', 'statement', 'same bytes already used by expenses', 1, 'HKD',
                1, 'identity', %s, 1, 'other', 'cash',
                'out', 'expense', 'test', 1, 'test',
                'test', 'pending', '[]'::jsonb, '{}'::jsonb
            )
            """,
            (tenant_id, run["id"], source["id"], datetime.now(timezone.utc), datetime.now(timezone.utc).date()),
        )
    result = start_wealth_review([str(sample)], actor="test")
    assert len(result["created"]) == 1
    kept = repository.find_source_file(tenant_id, digest)
    assert str(kept["id"]) == str(source["id"])
    with repository.connect() as conn:
        expense = conn.execute(
            "SELECT 1 FROM proposals WHERE source_file_id = %s",
            (source["id"],),
        ).fetchone()
    assert expense
    repository.reset_wealth(tenant_id, actor="test")
    assert repository.find_source_file(tenant_id, digest)
    repository.reset_expenses(tenant_id, actor="test")


def test_november_sample_waits_for_approval_and_report_states_assumptions():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    october = start_wealth_review([str(SAMPLES_DIR / "wealth" / "2026-10-futu.csv")], actor=DEMO_WEALTH_BASELINE, auto_approve=True)
    assert october["created"]
    november = start_wealth_review([str(SAMPLES_DIR / "wealth" / "2026-11-futu.csv")], actor="test")
    pending = repository.list_wealth_pending(tenant_id)
    assert pending, "November brokerage sample should wait for approval"
    assert repository.list_snapshots(tenant_id), "October baseline should already be stored"
    assert len(repository.list_snapshots(tenant_id)) == 1
    decide_wealth_proposal(str(pending[0]["id"]), "approved", actor="test")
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
    again = start_wealth_review([str(SAMPLES_DIR / "wealth" / "2026-11-futu.csv")], actor="test")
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
