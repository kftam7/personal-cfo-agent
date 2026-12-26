from core.config import SAMPLES_DIR
from core.graph import resume_expense_run, start_expense_run
from core.pipeline import suggested_decision
from db import repository


def setup_module() -> None:
    repository.init_db()
    tenant = repository.get_tenant()
    repository.reset_ledger(str(tenant["id"]), actor="test")


def test_delete_hides_an_approved_row_and_reset_allows_reingest():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])

    october = [str(path) for path in sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))]
    first = start_expense_run(october, actor="test")
    resume_expense_run(first["run_id"], {str(row["id"]): "approved" for row in first["pending"]}, actor="test")

    november = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.suffix in {".csv", ".pdf"}]
    second = start_expense_run(november, actor="test")
    decisions = {str(row["id"]): suggested_decision(row) for row in second["pending"]}
    resume_expense_run(second["run_id"], decisions, actor="test")

    ledger = repository.list_ledger(tenant_id, 2026, 11)
    assert ledger
    target = ledger[0]
    repository.delete_ledger_entry(tenant_id, str(target["id"]), "posted by mistake", "test")
    remaining = repository.list_ledger(tenant_id, 2026, 11)
    assert all(row["id"] != target["id"] for row in remaining)
    assert any(row["action"] == "deleted" for row in repository.list_audit(tenant_id))

    again = start_expense_run(november, actor="test")
    assert again["skipped_files"], "A deleted row must not reopen the same file by itself"

    repository.reset_ledger(tenant_id, actor="test")
    assert repository.list_ledger(tenant_id) == []
    assert repository.list_pending(tenant_id) == []
    restored = start_expense_run(november, actor="test")
    assert restored["pending"], "After reset the same statements can be ingested again"
    assert not restored["skipped_files"]
