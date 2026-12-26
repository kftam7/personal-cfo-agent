# Ledger Desk

A learning-focused financial reconciliation and wealth-tracking agent. The Expenses desk ingests expense statements, pauses for human approval, and writes an append-only ledger with a monthly expense report. The Wealth desk ingests brokerage CSVs and wealth statement PDFs, pauses for approval, and writes portfolio snapshots with a wealth report.

This is not a money-moving or advice-giving system. Report notes are observations from approved rows.

## What Expenses does

- Parses Alipay CSV exports, WeChat Pay Excel bills, Bank of China PDFs, Hang Seng statements, Hang Seng credit-card PDFs, mortgage repayment advice, sample CSVs, and text receipts
- Converts HKD, CNY, and USD with stored FX rates and source dates
- Classifies duplicates, transfers, installments, and new spend with Python `Decimal` rules
- Uses merchant embeddings only as a secondary note, never for amounts
- Requires a human decision before ledger writes, except the explicit October sample-baseline rule
- Ignores a re-uploaded file with the same SHA-256
- Shows a graphical monthly report from approved ledger rows: spend, category bars, share of spend, recent trend, flags, and the difference against a yearly expense target you can change during the year
- Exports a Markdown packet and ledger CSV
- Keeps its own ingest page, approval queue, ledger, monthly report, and audit log

## What Wealth does

- Parses HSBC, Bright Smart, Binance, Futu securities, and Futu crypto statement PDFs, and a brokerage CSV of holdings, cash, trades, dividends, fees, deposits, and withdrawals
- Converts HKD, CNY, USD, and JPY, and uses a statement exchange rate when the PDF prints one
- Combines the latest approved snapshot from each account in the wealth report
- Rolls weighted-average cost basis forward and calculates realized and unrealized P&L in Python
- Requires approval before a portfolio snapshot is stored, except the explicit October wealth baseline rule
- Shows allocation versus target, time-weighted and money-weighted returns, scenario paths with stated assumptions, and the difference against a yearly wealth target you can change during the year
- Labels trajectory notes as observations, not personalized advice
- Exports a Markdown packet and holdings CSV
- Keeps its own ingest page, approval queue, ledger, wealth report, audit log, and reset button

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

The same approval flow is also available with `streamlit run ui/app.py`. Open the app and choose Expenses or Wealth. On Expenses, load the October baseline, then the November sample statements, review that desk's approval queue, and submit decisions. On Wealth, load the October baseline, then the November brokerage sample, or upload the wealth statement PDFs, and approve each card. Each report can show the difference against the yearly target you save on that desk.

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

- `core/graph.py` — expense LangGraph flow with `interrupt_before` on human review
- `core/pdf.py` — PDF text extraction and scan OCR shared by both desks
- `core/rules.py` — deterministic matching
- `db/schema.sql` — multi-tenant event log, proposals, ledger, corrections, audit
- `expenses/` — expense statement parsing and the monthly expense report
- `main.py` — web entrypoint for the approval cards and reports
- `ui/app.py` — optional Streamlit view of the same flow
- `wealth/` — brokerage parsing, cost basis, returns, and scenario paths
- `samples/` — October baseline and November statements
- `samples/wealth/` — October and November brokerage samples
