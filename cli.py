"""CLI for the expense reconciliation flow."""

from __future__ import annotations

import argparse
from pathlib import Path

from core.graph import start_expense_run
from core.pipeline import suggested_decision
from db import repository


def main() -> None:
    parser = argparse.ArgumentParser(description="Expense reconciliation")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="Parse files and stop for approval")
    ingest.add_argument("paths", nargs="+")
    sub.add_parser("pending", help="List cards waiting for a decision")
    args = parser.parse_args()

    repository.init_db()
    tenant = repository.get_tenant()
    if args.command == "ingest":
        result = start_expense_run([str(Path(path)) for path in args.paths])
        print(f"run {result['run_id']} awaiting review: {len(result['pending'])} cards")
        for row in result["pending"]:
            print(
                f"- {row['id']} {row['classification']} {row['merchant_normalized']} "
                f"{row['amount_base']} suggest {suggested_decision(row)}"
            )
    elif args.command == "pending":
        for row in repository.list_pending(str(tenant["id"])):
            print(f"{row['id']} {row['status']} {row['classification']} {row['citation']}")


if __name__ == "__main__":
    main()
