from decimal import Decimal

from core.config import SAMPLES_DIR
from core.graph import resume_expense_run, start_expense_run
from core.money import money
from core.targets import expense_year_to_date, target_gap
from db import repository
from wealth.graph import start_wealth_review
from wealth.service import DEMO_WEALTH_BASELINE


def setup_module() -> None:
    repository.init_db()
    tenant = repository.get_tenant()
    repository.reset_ledger(str(tenant["id"]), actor="test")


def test_yearly_target_can_be_changed_and_report_shows_the_difference():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    repository.set_yearly_target(tenant_id, 2026, "expense", money("800000"), "test")
    repository.set_yearly_target(tenant_id, 2026, "expense", money("772006.56"), "test")
    assert repository.get_yearly_target(tenant_id, 2026, "expense") == money("772006.56")
    gap = target_gap(money("100"), money("772006.56"))
    assert gap["difference"] == "771906.56"
    assert gap["status"] == "under"
    over = target_gap(money("120"), money("100"))
    assert over["status"] == "over"
    assert over["difference"] == "-20.00"


def test_wealth_reset_leaves_expense_rows_and_expense_reset_leaves_snapshots():
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    october = sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))
    result = start_expense_run([str(path) for path in october], actor="test")
    decisions = {str(row["id"]): "approved" for row in result["pending"]}
    resume_expense_run(result["run_id"], decisions, actor="test")
    start_wealth_review([str(SAMPLES_DIR / "wealth" / "2026-10-futu.csv")], actor=DEMO_WEALTH_BASELINE, auto_approve=True)
    assert repository.list_ledger(tenant_id)
    assert repository.list_snapshots(tenant_id)

    repository.reset_wealth(tenant_id, actor="test")
    assert repository.list_ledger(tenant_id)
    assert repository.list_snapshots(tenant_id) == []
    assert repository.list_audit(tenant_id, scope="wealth")
    assert all(row["detail"].get("scope") != "wealth" or row["action"] == "reset" for row in repository.list_audit(tenant_id, scope="expense"))

    start_wealth_review([str(SAMPLES_DIR / "wealth" / "2026-10-futu.csv")], actor=DEMO_WEALTH_BASELINE, auto_approve=True)
    repository.reset_expenses(tenant_id, actor="test")
    assert repository.list_ledger(tenant_id) == []
    assert repository.list_snapshots(tenant_id)
    wealth_actions = {row["action"] for row in repository.list_audit(tenant_id, scope="wealth")}
    expense_actions = {row["action"] for row in repository.list_audit(tenant_id, scope="expense")}
    assert "wealth_file_ingested" in wealth_actions
    assert "wealth_file_ingested" not in expense_actions
    assert expense_year_to_date([]) == Decimal("0")
