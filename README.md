# Ledger Desk

Phase 1 of a learning-focused financial reconciliation agent. It ingests expense statements, applies deterministic matching rules, pauses for human approval, and writes an append-only ledger with a monthly expense report.

This is not a money-moving or advice-giving system. Report notes are observations from approved rows.

## What Phase 1 does

- Parses Alipay CSV exports, WeChat Pay Excel bills, Bank of China PDFs, Hang Seng statements, Hang Seng credit-card PDFs, mortgage repayment advice, sample CSVs, and text receipts
- Converts HKD, CNY, and USD with stored FX rates and source dates
- Classifies duplicates, transfers, installments, and new spend with Python `Decimal` rules
- Uses merchant embeddings only as a secondary note, never for amounts
- Requires a human decision before ledger writes, except the explicit October sample-baseline rule
- Ignores a re-uploaded file with the same SHA-256
- Shows a graphical monthly report from approved ledger rows: spend, category bars, share of spend, recent trend, and flags
- Exports a Markdown packet and ledger CSV

Phase 2 wealth tracking is not implemented yet.

## Run locally

PostgreSQL 16 is required. The `vector` extension is used when the database allows it; otherwise merchant notes are compared in the app.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/generate_samples.py
export DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:5432/financial
uvicorn main:app --host 127.0.0.1 --port 43127
```

The same approval flow is also available with `streamlit run ui/app.py`. Open the app, load the October baseline, then load the November sample statements. Review the approval queue and submit decisions. The monthly report appears after posting.

Optional structured extraction for unstructured files:

```bash
export LLM_API_KEY=...
export LLM_BASE_URL=https://api.x.ai/v1
export LLM_MODEL=grok-3
```

Without a key, the official Alipay, WeChat, Bank of China, Hang Seng, and credit-card layouts parse locally. A scanned mortgage advice is read with the bundled OCR packages. Uploads are limited to 5 MB, and only the base filename is kept. Wallet payments that also appear as Bank of China card charges are marked as duplicates for review. Model extraction runs only when a key is set and you opt in on the Ingest page, because that step sends unread file text to the configured provider.

## Tests

```bash
pytest
```

`requirements.txt` is the hosted app. Streamlit, sample-receipt generation, and tests use `requirements-dev.txt`.

## Layout

- `core/graph.py` — LangGraph flow with `interrupt_before` on human review
- `core/rules.py` — deterministic matching
- `db/schema.sql` — multi-tenant event log, proposals, ledger, corrections, audit
- `main.py` — web entrypoint for the approval cards and reports
- `ui/app.py` — optional Streamlit view of the same flow
- `samples/` — October baseline and November statements
