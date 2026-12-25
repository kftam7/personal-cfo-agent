from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Json

from core.config import BASE_CURRENCY, DEFAULT_TENANT_SLUG, ROOT, database_url
from core.money import money
from rag.embeddings import cosine, embed_text

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _adapt(value: Any) -> Any:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, UUID):
        return str(value)
    return value


def _vector_type_ready(conn: psycopg.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM pg_type WHERE typname = 'vector'").fetchone()
    return row is not None


def _prepare_vector_extension() -> bool:
    """Use pgvector when the database allows it. Hosted Postgres may not."""
    try:
        with psycopg.connect(database_url(), autocommit=True) as conn:
            try:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            except psycopg.Error:
                pass
            row = conn.execute("SELECT 1 FROM pg_type WHERE typname = 'vector'").fetchone()
            return row is not None
    except psycopg.Error:
        return False


def _schema_sql(use_vector: bool) -> str:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    if use_vector:
        return sql.replace("embedding real[]", "embedding vector(384)")
    return sql


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(database_url(), row_factory=dict_row)
    if _vector_type_ready(conn):
        register_vector(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    use_vector = _prepare_vector_extension()
    sql = _schema_sql(use_vector)
    with connect() as conn:
        conn.execute(sql)
        tenant = conn.execute(
            "SELECT id FROM tenants WHERE slug = %s",
            (DEFAULT_TENANT_SLUG,),
        ).fetchone()
        if tenant is None:
            tenant = conn.execute(
                """
                INSERT INTO tenants (slug, name, base_currency)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (DEFAULT_TENANT_SLUG, "Personal ledger", BASE_CURRENCY),
            ).fetchone()
        tenant_id = tenant["id"]
        for currency, rate, source_date in (
            ("HKD", "1", date(2026, 10, 1)),
            ("CNY", "1.08500000", date(2026, 10, 1)),
            ("USD", "7.78000000", date(2026, 10, 1)),
            ("HKD", "1", date(2026, 11, 1)),
            ("CNY", "1.08500000", date(2026, 11, 1)),
            ("USD", "7.78000000", date(2026, 11, 1)),
            ("JPY", "0.05200000", date(2026, 10, 1)),
            ("JPY", "0.05200000", date(2026, 11, 1)),
            ("HKD", "1", date(2026, 12, 1)),
            ("CNY", "1.08500000", date(2026, 12, 1)),
            ("USD", "7.78000000", date(2026, 12, 1)),
            ("JPY", "0.05200000", date(2026, 12, 1)),
        ):
            conn.execute(
                """
                INSERT INTO fx_rates (tenant_id, currency, rate_to_base, source, source_date)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, currency, source_date) DO NOTHING
                """,
                (tenant_id, currency, rate, "sample-hkma", source_date),
            )
        notes = [
            ("netflix", "Netflix Hong Kong is a monthly subscription. October sample charge was HKD 78."),
            ("haidilao", "Haidilao TST often appears on both a card statement and a paper receipt."),
            ("pure fitness", "Pure Fitness billed HKD 580 in the October sample."),
        ]
        for merchant, note in notes:
            existing = conn.execute(
                "SELECT id FROM merchant_notes WHERE tenant_id = %s AND merchant_normalized = %s",
                (tenant_id, merchant),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO merchant_notes (tenant_id, merchant_normalized, note, embedding)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (tenant_id, merchant, note, embed_text(merchant + " " + note)),
                )
        for asset_class, weight in (("hk_equity", "0.45"), ("us_equity", "0.25"), ("cash", "0.30")):
            conn.execute(
                """
                INSERT INTO allocation_targets (tenant_id, asset_class, target_weight)
                VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, asset_class) DO NOTHING
                """,
                (tenant_id, asset_class, weight),
            )


def get_tenant() -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM tenants WHERE slug = %s",
            (DEFAULT_TENANT_SLUG,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Tenant is missing; initialize the database first.")
        return row


def upsert_fx_rate(tenant_id: str, currency: str, rate: str, source: str, source_date: date) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO fx_rates (tenant_id, currency, rate_to_base, source, source_date)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, currency, source_date)
            DO UPDATE SET rate_to_base = EXCLUDED.rate_to_base, source = EXCLUDED.source
            """,
            (tenant_id, currency, rate, source, source_date),
        )


def fx_lookup(tenant_id: str, currency: str, on_date: date) -> tuple[Decimal, str, date]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT rate_to_base, source, source_date
            FROM fx_rates
            WHERE tenant_id = %s AND currency = %s AND source_date <= %s
            ORDER BY source_date DESC
            LIMIT 1
            """,
            (tenant_id, currency, on_date),
        ).fetchone()
    if row is None:
        raise ValueError(f"No FX rate for {currency} on or before {on_date}")
    return money(row["rate_to_base"]), row["source"], row["source_date"]


def append_event(conn, tenant_id, event_type, aggregate_type, aggregate_id, payload, actor) -> None:
    conn.execute(
        """
        INSERT INTO events (tenant_id, event_type, aggregate_type, aggregate_id, payload, actor)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (tenant_id, event_type, aggregate_type, str(aggregate_id), Json(payload), actor),
    )


def audit(conn, tenant_id, action, entity_type, entity_id, actor, detail) -> None:
    conn.execute(
        """
        INSERT INTO audit_log (tenant_id, action, entity_type, entity_id, actor, detail)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (tenant_id, action, entity_type, str(entity_id), actor, Json(detail)),
    )


def find_file_by_hash(tenant_id: str, digest: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM source_files WHERE tenant_id = %s AND content_sha256 = %s",
            (tenant_id, digest),
        ).fetchone()


def insert_source_file(conn, tenant_id, filename, source_kind, digest, size, status) -> dict:
    return conn.execute(
        """
        INSERT INTO source_files (tenant_id, filename, source_kind, content_sha256, byte_size, status)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (tenant_id, filename, source_kind, digest, size, status),
    ).fetchone()


def create_run(tenant_id: str, state: dict) -> dict:
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO reconciliation_runs (tenant_id, status, state)
            VALUES (%s, %s, %s)
            RETURNING *
            """,
            (tenant_id, "running", Json(state)),
        ).fetchone()
        return row


def update_run(run_id: str, status: str, state: dict) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE reconciliation_runs
            SET status = %s, state = %s, updated_at = now()
            WHERE id = %s
            """,
            (status, Json(_jsonable(state)), run_id),
        )


def insert_proposal(conn, proposal: dict) -> dict:
    return conn.execute(
        """
        INSERT INTO proposals (
            tenant_id, run_id, source_file_id, source_kind, source_row_key, occurred_at,
            merchant_raw, merchant_normalized, description, amount, currency,
            fx_rate, fx_source, fx_source_date, amount_base, category, account,
            direction, classification, classification_reason, confidence, citation,
            extractor, status, matched_proposal_id, flags, rag_note, raw
        ) VALUES (
            %(tenant_id)s, %(run_id)s, %(source_file_id)s, %(source_kind)s, %(source_row_key)s, %(occurred_at)s,
            %(merchant_raw)s, %(merchant_normalized)s, %(description)s, %(amount)s, %(currency)s,
            %(fx_rate)s, %(fx_source)s, %(fx_source_date)s, %(amount_base)s, %(category)s, %(account)s,
            %(direction)s, %(classification)s, %(classification_reason)s, %(confidence)s, %(citation)s,
            %(extractor)s, 'pending', %(matched_proposal_id)s, %(flags)s, %(rag_note)s, %(raw)s
        )
        RETURNING *
        """,
        {
            **proposal,
            "flags": Json(proposal.get("flags") or []),
            "raw": Json(proposal.get("raw") or {}),
        },
    ).fetchone()


def list_proposals(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM proposals
            WHERE tenant_id = %s
            ORDER BY occurred_at, merchant_normalized
            """,
            (tenant_id,),
        ).fetchall()


def list_pending(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM proposals
            WHERE tenant_id = %s AND status = 'pending'
            ORDER BY occurred_at, merchant_normalized
            """,
            (tenant_id,),
        ).fetchall()


def list_ledger(tenant_id: str, year: int | None = None, month: int | None = None) -> list[dict]:
    query = "SELECT * FROM ledger_entries WHERE tenant_id = %s AND status = 'approved'"
    params: list[Any] = [tenant_id]
    if year and month:
        query += " AND EXTRACT(YEAR FROM occurred_at) = %s AND EXTRACT(MONTH FROM occurred_at) = %s"
        params.extend([year, month])
    query += " ORDER BY occurred_at, merchant_normalized"
    with connect() as conn:
        return conn.execute(query, params).fetchall()


WEALTH_AUDIT_ENTITIES = ("wealth_proposal", "portfolio_snapshot", "wealth_report")
EXPENSE_AUDIT_ENTITIES = ("proposal", "ledger_entry", "monthly_report", "reconciliation_run", "ledger", "receipt")


def list_audit(tenant_id: str, limit: int = 200, scope: str | None = None) -> list[dict]:
    query = "SELECT * FROM audit_log WHERE tenant_id = %s"
    params: list[Any] = [tenant_id]
    if scope == "wealth":
        query += """
            AND (
                entity_type = ANY(%s)
                OR action LIKE 'wealth_%%'
                OR (entity_type = 'yearly_target' AND detail->>'kind' = 'wealth')
                OR (action = 'reset' AND detail->>'scope' = 'wealth')
            )
        """
        params.append(list(WEALTH_AUDIT_ENTITIES))
    elif scope == "expense":
        query += """
            AND (
                entity_type = ANY(%s)
                OR action IN ('file_ingested', 'idempotent_skip', 'corrected', 'deleted', 'report_generated')
                OR (entity_type = 'source_file' AND action NOT LIKE 'wealth_%%')
                OR (entity_type = 'yearly_target' AND detail->>'kind' = 'expense')
                OR (action = 'reset' AND COALESCE(detail->>'scope', 'all') IN ('expense', 'all'))
            )
        """
        params.append(list(EXPENSE_AUDIT_ENTITIES))
    query += " ORDER BY created_at DESC, id DESC LIMIT %s"
    params.append(limit)
    with connect() as conn:
        return conn.execute(query, params).fetchall()


def list_ledger_year(tenant_id: str, year: int, through_month: int) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM ledger_entries
            WHERE tenant_id = %s AND status = 'approved'
              AND EXTRACT(YEAR FROM occurred_at) = %s
              AND EXTRACT(MONTH FROM occurred_at) <= %s
            ORDER BY occurred_at, merchant_normalized
            """,
            (tenant_id, year, through_month),
        ).fetchall()


def get_yearly_target(tenant_id: str, year: int, kind: str) -> Decimal | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT amount_base FROM yearly_targets
            WHERE tenant_id = %s AND year = %s AND kind = %s
            """,
            (tenant_id, year, kind),
        ).fetchone()
    if row is None:
        return None
    return money(row["amount_base"])


def set_yearly_target(tenant_id: str, year: int, kind: str, amount: Decimal, actor: str) -> None:
    if kind not in {"expense", "wealth"}:
        raise ValueError("Target kind must be expense or wealth")
    if year < 2000 or year > 2100:
        raise ValueError("Enter a year between 2000 and 2100")
    amount = money(amount)
    if amount <= 0:
        raise ValueError("Enter a yearly target greater than zero")
    with connect() as conn:
        previous = conn.execute(
            """
            SELECT amount_base FROM yearly_targets
            WHERE tenant_id = %s AND year = %s AND kind = %s
            """,
            (tenant_id, year, kind),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO yearly_targets (tenant_id, year, kind, amount_base, updated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (tenant_id, year, kind)
            DO UPDATE SET amount_base = EXCLUDED.amount_base, updated_at = now()
            """,
            (tenant_id, year, kind, amount),
        )
        detail = {
            "kind": kind,
            "year": year,
            "amount": str(amount),
            "previous": str(previous["amount_base"]) if previous else None,
        }
        append_event(conn, tenant_id, "YearlyTargetSet", "yearly_target", f"{kind}:{year}", detail, actor)
        audit(conn, tenant_id, "yearly_target_set", "yearly_target", f"{kind}:{year}", actor, detail)


def list_anomalies(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM anomalies WHERE tenant_id = %s ORDER BY created_at DESC",
            (tenant_id,),
        ).fetchall()


def list_merchant_notes(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT merchant_normalized, note, embedding
            FROM merchant_notes
            WHERE tenant_id = %s AND embedding IS NOT NULL
            """,
            (tenant_id,),
        ).fetchall()


def source_file_has_rows(source_file_id: str) -> bool:
    with connect() as conn:
        proposal = conn.execute(
            "SELECT 1 FROM proposals WHERE source_file_id = %s LIMIT 1",
            (source_file_id,),
        ).fetchone()
        if proposal:
            return True
        receipt = conn.execute(
            "SELECT 1 FROM receipts WHERE source_file_id = %s LIMIT 1",
            (source_file_id,),
        ).fetchone()
        return receipt is not None


def discard_incomplete_source_file(source_file_id: str) -> None:
    with connect() as conn:
        referenced = conn.execute(
            """
            SELECT 1 FROM proposals WHERE source_file_id = %s
            UNION ALL
            SELECT 1 FROM receipts WHERE source_file_id = %s
            UNION ALL
            SELECT 1 FROM wealth_proposals WHERE source_file_id = %s
            LIMIT 1
            """,
            (source_file_id, source_file_id, source_file_id),
        ).fetchone()
        if referenced:
            return
        conn.execute("DELETE FROM source_files WHERE id = %s", (source_file_id,))


def nearest_note(tenant_id: str, embedding: list[float]) -> dict | None:
    with connect() as conn:
        column = conn.execute(
            """
            SELECT udt_name
            FROM information_schema.columns
            WHERE table_name = 'merchant_notes' AND column_name = 'embedding'
            """
        ).fetchone()
        if column and column["udt_name"] == "vector" and _vector_type_ready(conn):
            return conn.execute(
                """
                SELECT merchant_normalized, note, 1 - (embedding <=> %s::vector) AS score
                FROM merchant_notes
                WHERE tenant_id = %s AND embedding IS NOT NULL
                ORDER BY embedding <=> %s::vector
                LIMIT 1
                """,
                (embedding, tenant_id, embedding),
            ).fetchone()
        rows = conn.execute(
            """
            SELECT merchant_normalized, note, embedding
            FROM merchant_notes
            WHERE tenant_id = %s AND embedding IS NOT NULL
            """,
            (tenant_id,),
        ).fetchall()
    best = None
    for row in rows:
        stored = [float(value) for value in row["embedding"]]
        score = cosine(embedding, stored)
        if best is None or score > best["score"]:
            best = {"merchant_normalized": row["merchant_normalized"], "note": row["note"], "score": score}
    return best


def approved_history(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM ledger_entries
            WHERE tenant_id = %s AND status = 'approved'
            ORDER BY occurred_at
            """,
            (tenant_id,),
        ).fetchall()


def post_decision(tenant_id: str, proposal_id: str, decision: str, actor: str) -> None:
    if decision not in {"approved", "rejected"}:
        raise ValueError("Decision must be approved or rejected")
    with connect() as conn:
        proposal = conn.execute(
            "SELECT * FROM proposals WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, proposal_id),
        ).fetchone()
        if proposal is None:
            raise ValueError("Proposal not found")
        if proposal["status"] != "pending":
            return
        conn.execute(
            "UPDATE proposals SET status = %s WHERE id = %s",
            (decision, proposal_id),
        )
        append_event(
            conn,
            tenant_id,
            "ProposalDecided",
            "proposal",
            proposal_id,
            {"decision": decision, "classification": proposal["classification"]},
            actor,
        )
        audit(
            conn,
            tenant_id,
            decision,
            "proposal",
            proposal_id,
            actor,
            {"classification": proposal["classification"], "citation": proposal["citation"]},
        )
        if decision != "approved":
            return
        include = proposal["classification"] not in {"duplicate", "transfer", "income"}
        if proposal["classification"] == "income":
            include = False
        idempotency_key = f"{proposal['source_file_id']}:{proposal['source_row_key']}"
        existing = conn.execute(
            "SELECT id FROM ledger_entries WHERE tenant_id = %s AND idempotency_key = %s",
            (tenant_id, idempotency_key),
        ).fetchone()
        if existing:
            audit(conn, tenant_id, "idempotent_skip", "ledger", existing["id"], actor, {"key": idempotency_key})
            return
        entry = conn.execute(
            """
            INSERT INTO ledger_entries (
                tenant_id, proposal_id, occurred_at, merchant_normalized, description,
                amount, currency, fx_rate, fx_source, fx_source_date, amount_base,
                category, account, classification, include_in_expenses, citation,
                confidence, idempotency_key, status
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, 'approved'
            )
            RETURNING *
            """,
            (
                tenant_id,
                proposal_id,
                proposal["occurred_at"],
                proposal["merchant_normalized"],
                proposal["description"],
                proposal["amount"],
                proposal["currency"],
                proposal["fx_rate"],
                proposal["fx_source"],
                proposal["fx_source_date"],
                proposal["amount_base"],
                proposal["category"],
                proposal["account"],
                proposal["classification"],
                include,
                proposal["citation"],
                proposal["confidence"],
                idempotency_key,
            ),
        ).fetchone()
        append_event(
            conn,
            tenant_id,
            "LedgerPosted",
            "ledger_entry",
            entry["id"],
            {"proposal_id": str(proposal_id), "include_in_expenses": include},
            actor,
        )
        if proposal.get("source_kind") == "receipt":
            conn.execute(
                """
                INSERT INTO receipts (
                    tenant_id, source_file_id, proposal_id, merchant, occurred_at,
                    amount, currency, citation, confidence, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'approved')
                """,
                (
                    tenant_id,
                    proposal["source_file_id"],
                    proposal_id,
                    proposal["merchant_raw"],
                    proposal["occurred_at"],
                    proposal["amount"],
                    proposal["currency"],
                    proposal["citation"],
                    proposal["confidence"],
                ),
            )
        for flag in proposal["flags"] or []:
            conn.execute(
                """
                INSERT INTO anomalies (tenant_id, proposal_id, kind, detail, status)
                VALUES (%s, %s, %s, %s, 'recorded')
                """,
                (tenant_id, proposal_id, flag.get("kind", "flag"), Json(flag)),
            )


def record_correction(tenant_id: str, ledger_id: str, category: str, reason: str, actor: str) -> None:
    if not reason.strip():
        raise ValueError("A correction needs a reason")
    with connect() as conn:
        entry = conn.execute(
            "SELECT * FROM ledger_entries WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, ledger_id),
        ).fetchone()
        if entry is None or entry["status"] != "approved":
            raise ValueError("Ledger entry not found")
        before = {"category": entry["category"], "version": entry["version"]}
        after = {"category": category, "version": entry["version"] + 1}
        conn.execute(
            "UPDATE ledger_entries SET category = %s, version = version + 1 WHERE id = %s",
            (category, ledger_id),
        )
        conn.execute(
            """
            INSERT INTO corrections (tenant_id, ledger_entry_id, reason, before_state, after_state, actor)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (tenant_id, ledger_id, reason, Json(before), Json(after), actor),
        )
        append_event(conn, tenant_id, "LedgerCorrected", "ledger_entry", ledger_id, {"before": before, "after": after, "reason": reason}, actor)
        audit(conn, tenant_id, "corrected", "ledger_entry", ledger_id, actor, {"reason": reason, "after": after})


def delete_ledger_entry(tenant_id: str, ledger_id: str, reason: str, actor: str) -> None:
    if not reason.strip():
        raise ValueError("A deletion needs a reason")
    with connect() as conn:
        entry = conn.execute(
            "SELECT * FROM ledger_entries WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, ledger_id),
        ).fetchone()
        if entry is None or entry["status"] != "approved":
            raise ValueError("Ledger entry not found")
        conn.execute(
            """
            UPDATE ledger_entries
            SET status = 'deleted', include_in_expenses = false, version = version + 1
            WHERE id = %s
            """,
            (ledger_id,),
        )
        detail = {
            "reason": reason.strip(),
            "merchant": entry["merchant_normalized"],
            "amount": str(entry["amount"]),
            "currency": entry["currency"],
            "citation": entry["citation"],
        }
        append_event(conn, tenant_id, "LedgerDeleted", "ledger_entry", ledger_id, detail, actor)
        audit(conn, tenant_id, "deleted", "ledger_entry", ledger_id, actor, detail)


def reset_ledger(tenant_id: str, actor: str) -> None:
    """Clear both desks. Tests use this to start from an empty ledger."""
    reset_expenses(tenant_id, actor, record=False)
    reset_wealth(tenant_id, actor, record=False)
    with connect() as conn:
        conn.execute("ALTER TABLE events DISABLE TRIGGER events_no_update")
        conn.execute("DELETE FROM yearly_targets WHERE tenant_id = %s", (tenant_id,))
        conn.execute("DELETE FROM audit_log WHERE tenant_id = %s", (tenant_id,))
        conn.execute("DELETE FROM events WHERE tenant_id = %s", (tenant_id,))
        conn.execute("ALTER TABLE events ENABLE TRIGGER events_no_update")
        audit(conn, tenant_id, "reset", "tenant", tenant_id, actor, {"cleared": True, "scope": "all"})
    _clear_upload_files()


def reset_expenses(tenant_id: str, actor: str, record: bool = True) -> None:
    """Clear expense statements, the expense queue, the expense ledger, and the expense audit log."""
    with connect() as conn:
        source_ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM source_files WHERE tenant_id = %s AND source_kind <> 'brokerage'",
                (tenant_id,),
            ).fetchall()
        ]
        conn.execute("ALTER TABLE events DISABLE TRIGGER events_no_update")
        for table in (
            "corrections",
            "anomalies",
            "receipts",
            "ledger_entries",
            "proposals",
            "reconciliation_runs",
            "monthly_reports",
        ):
            conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant_id,))
        conn.execute(
            """
            DELETE FROM source_files
            WHERE tenant_id = %s
              AND source_kind <> 'brokerage'
              AND NOT EXISTS (
                SELECT 1 FROM wealth_proposals WHERE wealth_proposals.source_file_id = source_files.id
              )
            """,
            (tenant_id,),
        )
        conn.execute(
            """
            DELETE FROM events
            WHERE tenant_id = %s
              AND (
                aggregate_type = ANY(%s)
                OR (aggregate_type = 'source_file' AND aggregate_id = ANY(%s))
              )
            """,
            (tenant_id, list(EXPENSE_AUDIT_ENTITIES), source_ids or [""]),
        )
        if record:
            conn.execute(
                """
                DELETE FROM audit_log
                WHERE tenant_id = %s
                  AND (
                    entity_type = ANY(%s)
                    OR (entity_type = 'source_file' AND action NOT LIKE 'wealth_%%')
                    OR (entity_type = 'yearly_target' AND detail->>'kind' = 'expense')
                    OR (action = 'reset' AND detail->>'scope' = 'expense')
                  )
                """,
                (tenant_id, list(EXPENSE_AUDIT_ENTITIES)),
            )
        conn.execute("ALTER TABLE events ENABLE TRIGGER events_no_update")
        if record:
            audit(conn, tenant_id, "reset", "tenant", tenant_id, actor, {"cleared": True, "scope": "expense"})


def reset_wealth(tenant_id: str, actor: str, record: bool = True) -> None:
    """Clear brokerage files, wealth cards, snapshots, and the wealth audit log."""
    with connect() as conn:
        source_ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM source_files WHERE tenant_id = %s AND source_kind = 'brokerage'",
                (tenant_id,),
            ).fetchall()
        ]
        conn.execute("ALTER TABLE events DISABLE TRIGGER events_no_update")
        for table in (
            "holdings",
            "investment_activity",
            "portfolio_snapshots",
            "wealth_proposals",
            "wealth_reports",
        ):
            conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant_id,))
        conn.execute(
            """
            DELETE FROM source_files
            WHERE tenant_id = %s
              AND source_kind = 'brokerage'
              AND NOT EXISTS (SELECT 1 FROM proposals WHERE proposals.source_file_id = source_files.id)
              AND NOT EXISTS (SELECT 1 FROM receipts WHERE receipts.source_file_id = source_files.id)
            """,
            (tenant_id,),
        )
        conn.execute(
            """
            DELETE FROM events
            WHERE tenant_id = %s
              AND (
                aggregate_type = ANY(%s)
                OR (aggregate_type = 'source_file' AND aggregate_id = ANY(%s))
              )
            """,
            (tenant_id, list(WEALTH_AUDIT_ENTITIES), source_ids or [""]),
        )
        if record:
            conn.execute(
                """
                DELETE FROM audit_log
                WHERE tenant_id = %s
                  AND (
                    entity_type = ANY(%s)
                    OR action LIKE 'wealth_%%'
                    OR (entity_type = 'yearly_target' AND detail->>'kind' = 'wealth')
                    OR (action = 'reset' AND detail->>'scope' = 'wealth')
                  )
                """,
                (tenant_id, list(WEALTH_AUDIT_ENTITIES)),
            )
        conn.execute("ALTER TABLE events ENABLE TRIGGER events_no_update")
        if record:
            audit(conn, tenant_id, "reset", "tenant", tenant_id, actor, {"cleared": True, "scope": "wealth"})


def _clear_upload_files() -> None:
    from core.config import EXPORT_DIR, UPLOAD_DIR

    for folder in (UPLOAD_DIR, EXPORT_DIR):
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if path.is_file():
                path.unlink()


def save_report(tenant_id: str, year: int, month: int, body: dict, markdown: str) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO monthly_reports (tenant_id, year, month, body, markdown)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (tenant_id, year, month, Json(body), markdown),
        )
        audit(conn, tenant_id, "report_generated", "monthly_report", f"{year}-{month:02d}", "system", {"year": year, "month": month})


def find_source_file(tenant_id: str, digest: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM source_files WHERE tenant_id = %s AND content_sha256 = %s",
            (tenant_id, digest),
        ).fetchone()


def wealth_proposal_for_source(source_file_id: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM wealth_proposals WHERE source_file_id = %s ORDER BY created_at DESC LIMIT 1",
            (source_file_id,),
        ).fetchone()


def insert_wealth_source(tenant_id: str, filename: str, digest: str, size: int, actor: str) -> dict:
    with connect() as conn:
        source = insert_source_file(conn, tenant_id, filename, "brokerage", digest, size, "parsed")
        append_event(conn, tenant_id, "WealthFileIngested", "source_file", str(source["id"]), {"filename": filename}, actor)
        audit(conn, tenant_id, "wealth_file_ingested", "source_file", str(source["id"]), actor, {"filename": filename})
        return source


def insert_wealth_proposal(tenant_id: str, source_file_id: str, as_of, account: str, payload: dict, citation: str) -> dict:
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO wealth_proposals (tenant_id, source_file_id, as_of, account, payload, citation)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (tenant_id, source_file_id, as_of, account, Json(payload), citation),
        ).fetchone()
        audit(conn, tenant_id, "wealth_card_created", "wealth_proposal", str(row["id"]), "system", {"as_of": str(as_of)})
        return row


def list_wealth_pending(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM wealth_proposals
            WHERE tenant_id = %s AND status = 'pending'
            ORDER BY as_of, account
            """,
            (tenant_id,),
        ).fetchall()


def get_wealth_proposal(tenant_id: str, proposal_id: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM wealth_proposals WHERE tenant_id = %s AND id = %s",
            (tenant_id, proposal_id),
        ).fetchone()


def set_wealth_proposal_status(tenant_id: str, proposal_id: str, status: str, actor: str) -> None:
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE wealth_proposals SET status = %s
            WHERE tenant_id = %s AND id = %s AND status = 'pending'
            RETURNING *
            """,
            (status, tenant_id, proposal_id),
        ).fetchone()
        if row is None:
            raise ValueError("Wealth card not found")
        audit(conn, tenant_id, status, "wealth_proposal", proposal_id, actor, {"as_of": str(row["as_of"])})
        append_event(conn, tenant_id, "WealthDecision", "wealth_proposal", proposal_id, {"status": status}, actor)


def latest_security_lots(tenant_id: str, account: str, before) -> list[dict]:
    with connect() as conn:
        snapshot = conn.execute(
            """
            SELECT id FROM portfolio_snapshots
            WHERE tenant_id = %s AND account = %s AND as_of < %s AND status = 'approved'
            ORDER BY as_of DESC
            LIMIT 1
            """,
            (tenant_id, account, before),
        ).fetchone()
        if snapshot is None:
            return []
        rows = conn.execute(
            """
            SELECT symbol, name, asset_class, quantity, cost_price, currency
            FROM holdings
            WHERE snapshot_id = %s AND asset_class <> 'cash'
            """,
            (snapshot["id"],),
        ).fetchall()
    return [
        {
            "symbol": row["symbol"],
            "name": row["name"],
            "asset_class": row["asset_class"],
            "quantity": money(row["quantity"]),
            "cost_price": money(row["cost_price"]),
            "currency": row["currency"],
            "kind": "holding",
        }
        for row in rows
    ]


def post_wealth_snapshot(tenant_id: str, proposal: dict, actor: str) -> dict:
    payload = proposal["payload"]
    with connect() as conn:
        locked = conn.execute(
            "SELECT * FROM wealth_proposals WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, proposal["id"]),
        ).fetchone()
        if locked is None or locked["status"] != "pending":
            raise ValueError("Wealth card not found")
        snapshot = conn.execute(
            """
            INSERT INTO portfolio_snapshots (
                tenant_id, proposal_id, as_of, account, market_value_base, cost_basis_base,
                cash_base, realized_pnl_base, unrealized_pnl_base, citation
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                tenant_id,
                proposal["id"],
                proposal["as_of"],
                proposal["account"],
                payload["market_value_base"],
                payload["cost_basis_base"],
                payload["cash_base"],
                payload["realized_pnl_base"],
                payload["unrealized_pnl_base"],
                proposal["citation"],
            ),
        ).fetchone()
        for row in payload["holdings"]:
            conn.execute(
                """
                INSERT INTO holdings (
                    tenant_id, snapshot_id, symbol, name, asset_class, quantity, price, cost_price,
                    currency, fx_rate, fx_source, fx_source_date, market_value_base, cost_basis_base, citation
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id,
                    snapshot["id"],
                    row["symbol"],
                    row["name"],
                    row["asset_class"],
                    row["quantity"],
                    row["price"],
                    row["cost_price"],
                    row["currency"],
                    row["fx_rate"],
                    row["fx_source"],
                    row["fx_source_date"],
                    row["market_value_base"],
                    row["cost_basis_base"],
                    row["citation"],
                ),
            )
        for row in payload["activity"]:
            conn.execute(
                """
                INSERT INTO investment_activity (
                    tenant_id, snapshot_id, occurred_on, kind, symbol, quantity, price,
                    amount, currency, fee, amount_base, citation
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_id,
                    snapshot["id"],
                    row["occurred_on"],
                    row["kind"],
                    row["symbol"],
                    row["quantity"],
                    row["price"],
                    row["amount"],
                    row["currency"],
                    row["fee"],
                    row["amount_base"],
                    row["citation"],
                ),
            )
        conn.execute(
            "UPDATE wealth_proposals SET status = 'approved' WHERE id = %s",
            (proposal["id"],),
        )
        append_event(
            conn,
            tenant_id,
            "SnapshotPosted",
            "portfolio_snapshot",
            str(snapshot["id"]),
            {"as_of": str(proposal["as_of"]), "market_value_base": payload["market_value_base"]},
            actor,
        )
        audit(conn, tenant_id, "approved", "wealth_proposal", str(proposal["id"]), actor, {"snapshot_id": str(snapshot["id"])})
        return snapshot


def list_snapshots(tenant_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT s.*, p.payload
            FROM portfolio_snapshots s
            LEFT JOIN wealth_proposals p ON p.id = s.proposal_id
            WHERE s.tenant_id = %s AND s.status = 'approved'
            ORDER BY s.as_of, s.created_at
            """,
            (tenant_id,),
        ).fetchall()


def list_holdings(snapshot_id: str) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM holdings WHERE snapshot_id = %s ORDER BY asset_class, symbol",
            (snapshot_id,),
        ).fetchall()


def allocation_targets(tenant_id: str) -> dict[str, Decimal]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT asset_class, target_weight FROM allocation_targets WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchall()
    return {row["asset_class"]: money(row["target_weight"]) for row in rows}


def save_wealth_report(tenant_id: str, as_of, body: dict, markdown: str) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO wealth_reports (tenant_id, as_of, body, markdown)
            VALUES (%s, %s, %s, %s)
            """,
            (tenant_id, as_of, Json(body), markdown),
        )


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def ensure_dirs() -> None:
    from core.config import EXPORT_DIR, UPLOAD_DIR

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
