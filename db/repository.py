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


def get_tenant() -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM tenants WHERE slug = %s",
            (DEFAULT_TENANT_SLUG,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Tenant is missing; initialize the database first.")
        return row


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


def list_audit(tenant_id: str, limit: int = 200) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT * FROM audit_log
            WHERE tenant_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """,
            (tenant_id, limit),
        ).fetchall()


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
    """Clear ingested statements, the queue, the ledger, and the audit history for a fresh run."""
    with connect() as conn:
        conn.execute("ALTER TABLE events DISABLE TRIGGER events_no_update")
        for table in (
            "corrections",
            "anomalies",
            "receipts",
            "ledger_entries",
            "proposals",
            "reconciliation_runs",
            "source_files",
            "monthly_reports",
            "audit_log",
            "events",
        ):
            conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tenant_id,))
        conn.execute("ALTER TABLE events ENABLE TRIGGER events_no_update")
        audit(conn, tenant_id, "reset", "tenant", tenant_id, actor, {"cleared": True})
    _clear_upload_files()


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
