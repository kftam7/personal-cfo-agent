import asyncio

from core.config import SAMPLES_DIR
from core.graph import resume_expense_run, start_expense_run
from db import repository
from mcp_server.server import server
from mcp_server.tools import get_monthly_expense_report, list_pending_proposals, search_transactions
from wealth.graph import start_wealth_review
from wealth.service import DEMO_WEALTH_BASELINE


def setup_module() -> None:
    repository.init_db()
    tenant = repository.get_tenant()
    repository.reset_ledger(str(tenant["id"]), actor="test")
    october = [str(path) for path in sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))]
    started = start_expense_run(october, actor="test")
    resume_expense_run(started["run_id"], {str(row["id"]): "approved" for row in started["pending"]}, actor="test")
    start_wealth_review(
        [str(SAMPLES_DIR / "wealth" / "2026-10-futu.csv")],
        actor=DEMO_WEALTH_BASELINE,
        auto_approve=True,
    )


def test_mcp_tools_read_approved_rows_and_do_not_expose_writes():
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == {
        "get_monthly_expense_report",
        "list_pending_proposals",
        "get_portfolio_snapshot",
        "search_transactions",
        "get_audit_log",
    }
    report = get_monthly_expense_report(2026, 10)
    assert report["year"] == 2026
    assert report["month"] == 10
    rows = search_transactions(year=2026, month=10, limit=5)
    assert rows
    assert list_pending_proposals() == []

    result = asyncio.run(server.call_tool("get_portfolio_snapshot", {}))
    assert result.is_error is False
    assert "Futu" in result.content[0].text
