from pathlib import Path

from core.config import SAMPLES_DIR
from core.graph import resume_run, start_run
from core.pipeline import suggested_decision
from db import repository


def setup_module() -> None:
    repository.init_db()
    with repository.connect() as conn:
        conn.execute(
            """
            TRUNCATE monthly_reports, corrections, anomalies, receipts, ledger_entries,
                     proposals, reconciliation_runs, source_files, events, audit_log
            RESTART IDENTITY CASCADE
            """
        )


def test_sample_month_detects_duplicate_and_posts_after_approval():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])

    october = [str(path) for path in sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))]
    first = start_run(october, actor="test")
    resume_run(first["run_id"], {str(row["id"]): "approved" for row in first["pending"]}, actor="test")

    november = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.suffix in {".csv", ".pdf"}]
    second = start_run(november, actor="test")
    pending = second["pending"]
    assert pending, "November ingest should create approval cards"
    classifications = {row["classification"] for row in pending}
    assert "duplicate" in classifications
    assert "transfer" in classifications
    assert "installment" in classifications
    hike_merchants = {
        row["merchant_normalized"]
        for row in pending
        if any(flag.get("kind") == "price_hike" for flag in (row["flags"] or []))
    }
    assert "netflix" in hike_merchants
    assert "pure fitness" in hike_merchants

    again = start_run(november, actor="test")
    assert again["skipped_files"], "Re-uploading the same files must not create a second set of rows"

    decisions = {str(row["id"]): suggested_decision(row) for row in pending}
    resume_run(second["run_id"], decisions, actor="test")
    ledger = repository.list_ledger(tenant_id, 2026, 11)
    assert ledger
    expenses = [row for row in ledger if row["include_in_expenses"]]
    assert expenses
    assert all(row["classification"] != "transfer" or not row["include_in_expenses"] for row in ledger)
    audit = repository.list_audit(tenant_id)
    assert any(row["action"] == "approved" for row in audit)
