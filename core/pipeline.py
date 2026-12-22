from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from core.config import MAX_UPLOAD_BYTES
from core.rules import classify_records, merchant_similarity
from core.tools.extraction import extract_path
from db import repository
from phase1.normalize import normalize_rows
from phase1.parsers import detect_source_kind
from rag.embeddings import cosine, embed_text


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ingest_files(
    tenant_id: str,
    run_id: str,
    paths: list[Path],
    actor: str,
    allow_llm: bool = False,
) -> tuple[list[dict], list[dict]]:
    extracted: list[dict] = []
    skipped: list[dict] = []
    seen_digests: set[str] = set()
    with repository.connect() as conn:
        for path in paths:
            digest = file_digest(path)
            if digest in seen_digests:
                skipped.append({"filename": path.name, "reason": "identical file already ingested", "file_id": ""})
                continue
            seen_digests.add(digest)
            existing = conn.execute(
                "SELECT * FROM source_files WHERE tenant_id = %s AND content_sha256 = %s",
                (tenant_id, digest),
            ).fetchone()
            if existing and repository.source_file_has_rows(str(existing["id"])):
                skipped.append({"filename": path.name, "reason": "identical file already ingested", "file_id": str(existing["id"])})
                repository.audit(conn, tenant_id, "idempotent_skip", "source_file", existing["id"], actor, {"filename": path.name})
                continue
            if existing:
                # A timed-out upload can record the file before any approval card is stored.
                repository.discard_incomplete_source_file(str(existing["id"]))
            kind = detect_source_kind(path.name)
            source = repository.insert_source_file(conn, tenant_id, path.name, kind, digest, path.stat().st_size, "parsed")
            repository.append_event(
                conn,
                tenant_id,
                "FileIngested",
                "source_file",
                source["id"],
                {"filename": path.name, "sha256": digest, "run_id": run_id},
                actor,
            )
            repository.audit(conn, tenant_id, "file_ingested", "source_file", source["id"], actor, {"filename": path.name})
            if path.stat().st_size > MAX_UPLOAD_BYTES:
                raise ValueError(f"{path.name} is larger than 5 MB")
            for row in extract_path(path, allow_llm=allow_llm):
                row["source_file_id"] = source["id"]
                row["source_kind"] = row.get("source_kind") or kind
                extracted.append(row)
    return extracted, skipped


def build_proposals(tenant_id: str, run_id: str, extracted: list[dict], actor: str) -> list[dict]:
    fx_cache: dict[tuple[str, object], tuple] = {}

    def lookup(currency: str, on_date):
        key = (currency, on_date)
        if key not in fx_cache:
            fx_cache[key] = repository.fx_lookup(tenant_id, currency, on_date)
        return fx_cache[key]

    normalized = normalize_rows(extracted, lookup)
    history = repository.approved_history(tenant_id)
    stored_notes = repository.list_merchant_notes(tenant_id)
    embeddings: dict[str, list[float]] = {}

    def embedding_for(merchant: str) -> list[float]:
        if merchant not in embeddings:
            embeddings[merchant] = embed_text(merchant)
        return embeddings[merchant]

    rag_scores: dict[tuple[str, str], Decimal] = {}
    notes: dict[str, str] = {}
    for row in normalized:
        embedding = embedding_for(row["merchant_normalized"])
        note = _nearest_stored_note(stored_notes, embedding)
        if note and Decimal(str(note["score"])) >= Decimal("0.55"):
            notes[row["source_row_key"]] = f"{note['note']} (similarity {Decimal(str(note['score'])):.2f})"
        for other in normalized:
            if other["source_row_key"] == row["source_row_key"]:
                continue
            rag_scores[(row["merchant_normalized"], other["merchant_normalized"])] = cosine(
                embedding, embedding_for(other["merchant_normalized"])
            )

    classified = classify_records(normalized, history, rag_scores)
    stored = []
    key_to_id: dict[str, str] = {}
    with repository.connect() as conn:
        for item in classified:
            payload = {
                "tenant_id": tenant_id,
                "run_id": run_id,
                "source_file_id": item.get("source_file_id"),
                "source_kind": item.get("source_kind") or "generic",
                "source_row_key": item["source_row_key"],
                "occurred_at": item["occurred_at"],
                "merchant_raw": item["merchant_raw"],
                "merchant_normalized": item["merchant_normalized"],
                "description": item["description"],
                "amount": item["amount"],
                "currency": item["currency"],
                "fx_rate": item["fx_rate"],
                "fx_source": item["fx_source"],
                "fx_source_date": item["fx_source_date"],
                "amount_base": item["amount_base"],
                "category": item["category"],
                "account": item["account"],
                "direction": item["direction"],
                "classification": item["classification"],
                "classification_reason": item["classification_reason"],
                "confidence": item["confidence"],
                "citation": item["citation"],
                "extractor": item["extractor"],
                "matched_proposal_id": None,
                "flags": item.get("flags") or [],
                "rag_note": notes.get(item["source_row_key"]),
                "raw": {"matched_key": item.get("matched_key"), "external_id": item.get("external_id")},
            }
            saved = repository.insert_proposal(conn, payload)
            key_to_id[item["source_row_key"]] = str(saved["id"])
            stored.append(saved)
            repository.append_event(
                conn,
                tenant_id,
                "ProposalCreated",
                "proposal",
                saved["id"],
                {"classification": saved["classification"], "citation": saved["citation"]},
                actor,
            )
        for item, saved in zip(classified, stored):
            matched = item.get("matched_key")
            if matched and matched in key_to_id:
                conn.execute(
                    "UPDATE proposals SET matched_proposal_id = %s WHERE id = %s",
                    (key_to_id[matched], saved["id"]),
                )
        repository.audit(
            conn,
            tenant_id,
            "proposals_ready",
            "reconciliation_run",
            run_id,
            actor,
            {"count": len(stored)},
        )
    return stored


def apply_decisions(tenant_id: str, decisions: dict[str, str], actor: str) -> None:
    pending = {str(row["id"]): row for row in repository.list_pending(tenant_id)}
    missing = [pid for pid in pending if pid not in decisions]
    if missing:
        raise ValueError("Every pending card needs an approve or reject decision.")
    for proposal_id, decision in decisions.items():
        if proposal_id in pending:
            repository.post_decision(tenant_id, proposal_id, decision, actor)


def _embedding_values(value: object) -> list[float]:
    if hasattr(value, "to_list"):
        value = value.to_list()
    elif hasattr(value, "tolist"):
        value = value.tolist()
    return [float(item) for item in value]


def _nearest_stored_note(stored_notes: list[dict], embedding: list[float]) -> dict | None:
    best = None
    for row in stored_notes:
        stored = _embedding_values(row["embedding"])
        score = cosine(embedding, stored)
        if best is None or score > best["score"]:
            best = {"merchant_normalized": row["merchant_normalized"], "note": row["note"], "score": score}
    return best


def suggested_decision(proposal: dict) -> str:
    if proposal["classification"] == "duplicate":
        return "rejected"
    return "approved"
