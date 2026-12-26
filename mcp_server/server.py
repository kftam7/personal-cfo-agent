"""MCP server exposing read-only ledger tools over stdio."""

from mcp.server import MCPServer

from mcp_server.tools import (
    get_audit_log,
    get_monthly_expense_report,
    get_portfolio_snapshot,
    list_pending_proposals,
    search_transactions,
)

server = MCPServer("personal-cfo-ledger")


@server.tool(name="get_monthly_expense_report")
def monthly_expense_report(year: int, month: int) -> dict:
    """Return the approved monthly expense report for one month."""
    return get_monthly_expense_report(year, month)


@server.tool(name="list_pending_proposals")
def pending_proposals() -> list:
    """List expense and wealth cards waiting for a human decision."""
    return list_pending_proposals()


@server.tool(name="get_portfolio_snapshot")
def portfolio_snapshot() -> dict:
    """Return the latest approved wealth snapshot for each account."""
    return get_portfolio_snapshot()


@server.tool(name="search_transactions")
def transactions(
    merchant: str = "",
    category: str = "",
    year: int | None = None,
    month: int | None = None,
    limit: int = 50,
) -> list:
    """Search approved ledger rows by merchant, category, and month."""
    return search_transactions(merchant, category, year, month, limit)


@server.tool(name="get_audit_log")
def audit_log(limit: int = 50, scope: str = "") -> list:
    """Return recent audit entries for the expense desk, the wealth desk, or both."""
    return get_audit_log(limit, scope)


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
