from pathlib import Path

from core.config import SAMPLES_DIR
from core.graph import resume_expense_run, start_expense_run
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
    first = start_expense_run(october, actor="test")
    resume_expense_run(first["run_id"], {str(row["id"]): "approved" for row in first["pending"]}, actor="test")

    november = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.suffix in {".csv", ".pdf"}]
    second = start_expense_run(november, actor="test")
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

    again = start_expense_run(november, actor="test")
    assert again["skipped_files"], "Re-uploading the same files must not create a second set of rows"

    decisions = {str(row["id"]): suggested_decision(row) for row in pending}
    resume_expense_run(second["run_id"], decisions, actor="test")
    ledger = repository.list_ledger(tenant_id, 2026, 11)
    assert ledger
    expenses = [row for row in ledger if row["include_in_expenses"]]
    assert expenses
    assert all(row["classification"] != "transfer" or not row["include_in_expenses"] for row in ledger)
    audit = repository.list_audit(tenant_id)
    assert any(row["action"] == "approved" for row in audit)


def test_incomplete_source_file_can_be_parsed_again():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    repository.reset_ledger(tenant_id, actor="test")
    sample = next((SAMPLES_DIR / "2026-11").glob("*.csv"))
    digest = __import__("hashlib").sha256(sample.read_bytes()).hexdigest()
    with repository.connect() as conn:
        repository.insert_source_file(conn, tenant_id, sample.name, "generic", digest, sample.stat().st_size, "parsed")
    result = start_expense_run([str(sample)], actor="test")
    assert result["pending"], "A file recorded without approval cards should be parsed again"
    assert not result["skipped_files"]
