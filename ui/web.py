from __future__ import annotations

import csv
import html
import io
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from core.config import DEMO_BASELINE_RULE, SAMPLES_DIR, llm_api_key
from core.graph import resume_run, start_run
from core.pipeline import suggested_decision
from core.uploads import save_upload
from core.viewer import verified_viewer
from db import repository
from phase1.report import build_monthly_report

app = FastAPI(title="Ledger Desk")

NAV = [
    ("/", "Ingest"),
    ("/queue", "Approval queue"),
    ("/report", "Monthly report"),
    ("/ledger", "Ledger"),
    ("/audit", "Audit log"),
]


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def boot() -> dict:
    repository.ensure_dirs()
    repository.init_db()
    return repository.get_tenant()


def boot_or_error() -> tuple[dict | None, HTMLResponse | None]:
    try:
        return boot(), None
    except Exception as exc:
        return None, fail(str(exc))


def same_origin_write(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site in {"same-origin", "none"}
    origin = request.headers.get("origin")
    return bool(origin) and origin.lower() != "null"


@app.middleware("http")
async def guard_writes(request: Request, call_next):
    try:
        viewer = verified_viewer(dict(request.headers))
    except Exception:
        viewer = {"verified": False, "reason": "identity_check_failed"}
    if not viewer.get("verified"):
        denied = HTMLResponse("Sign in to open Ledger Desk.", status_code=401)
        denied.headers["Cache-Control"] = "private, no-store"
        return denied
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not same_origin_write(request):
        refused = HTMLResponse("This form can only be submitted from Ledger Desk.", status_code=403)
        refused.headers["Cache-Control"] = "private, no-store"
        return refused
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def page(title: str, body: str, pending_count: int, notice: str = "") -> HTMLResponse:
    links = "".join(f'<a href="{href}">{label}</a>' for href, label in NAV)
    banner = f'<p class="notice">{esc(notice)}</p>' if notice else ""
    document = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)} · Ledger Desk</title>
  <style>
    :root {{ color-scheme: light; }}
    body {{ margin: 0; font: 16px/1.45 "Segoe UI", sans-serif; background: #f4f1ea; color: #1c2421; }}
    header, main {{ max-width: 1080px; margin: 0 auto; padding: 1.2rem; }}
    header {{ display: flex; flex-wrap: wrap; gap: 0.8rem 1.2rem; align-items: baseline; }}
    nav {{ display: flex; flex-wrap: wrap; gap: 0.8rem; }}
    a {{ color: #1f4d45; }}
    .card {{ background: #fffdf8; border: 1px solid #e4ddd0; padding: 1rem; margin: 0.8rem 0; }}
    .muted {{ color: #3d4a45; }}
    .notice {{ background: #e7f0ec; padding: 0.7rem 0.9rem; }}
    button, .button {{ background: #1f4d45; color: white; border: 0; padding: 0.55rem 0.8rem; text-decoration: none; display: inline-block; }}
    select, input[type="text"], input:not([type]) {{ max-width: 100%; box-sizing: border-box; }}
    button.danger {{ background: #8a3030; }}
    table {{ width: 100%; border-collapse: collapse; background: #fffdf8; }}
    th, td {{ text-align: left; padding: 0.45rem; border-bottom: 1px solid #e4ddd0; vertical-align: top; }}
    .row {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
    .row > * {{ flex: 1 1 240px; }}
    @media (max-width: 700px) {{ table {{ display: block; overflow-x: auto; }} }}
  </style>
</head>
<body>
  <header>
    <strong>Ledger Desk</strong>
    <nav>{links}</nav>
    <span class="muted">{pending_count} waiting</span>
  </header>
  <main>
    <h1>{esc(title)}</h1>
    {banner}
    {body}
  </main>
</body>
</html>"""
    return HTMLResponse(document)


def fail(message: str) -> HTMLResponse:
    return page("Could not continue", f"<p>{esc(message)}</p>", 0)


@app.get("/", response_class=HTMLResponse)
def ingest_page(request: Request) -> HTMLResponse:
    try:
        tenant = boot()
    except Exception as exc:
        return fail(str(exc))
    pending = repository.list_pending(str(tenant["id"]))
    llm = ""
    if llm_api_key():
        llm = """
        <label><input type="checkbox" name="allow_llm" value="1">
        Send text from files the local parser cannot read to the configured model provider</label>
        """
        intro = (
            "A model key is configured. Known layouts still parse locally. "
            "Unread file text is sent to that provider only if you opt in below."
        )
    else:
        intro = "No model key is set. Sample CSVs and text PDFs parse locally, and statement text stays in this app."
    body = f"""
    <p>Statements are checked by rules and written to the ledger only after you approve them. Base currency is HKD.</p>
    <p class="muted">{esc(intro)}</p>
    <div class="row">
      <form class="card" method="post" action="/baseline">
        <h2>October baseline</h2>
        <p>Loads the prior month so November price checks have history. This uses the explicit demo baseline rule.</p>
        <button type="submit">Load October baseline</button>
      </form>
      <form class="card" method="post" action="/samples/november">
        <h2>November samples</h2>
        <p>Includes a wallet transfer, a receipt that matches a card charge, price increases, an installment, and CNY spend.</p>
        <button type="submit">Load November sample statements</button>
      </form>
    </div>
    <form class="card" method="post" action="/upload" enctype="multipart/form-data">
      <h2>Upload statements</h2>
      <p>CSV, WeChat Excel, PDF, or receipt image, up to 5 MB each. Re-uploading the same bytes is ignored.</p>
      <input type="file" name="files" multiple accept=".csv,.xlsx,.pdf,.png,.jpg,.jpeg">
      {llm}
      <p><button type="submit">Parse uploaded files</button></p>
    </form>
    <form class="card" method="post" action="/reset">
      <h2>Reset data</h2>
      <p>Clears uploaded statements, the approval queue, the ledger, and the audit log so you can try again. FX rates and merchant notes stay.</p>
      <label><input type="checkbox" name="confirm" value="1" required> I want to clear this ledger</label>
      <p><button class="danger" type="submit">Reset all data</button></p>
    </form>
    """
    return page("Bring in statements", body, len(pending), request.query_params.get("notice", ""))


@app.post("/reset")
def reset_data(confirm: str | None = Form(default=None)) -> Response:
    if confirm != "1":
        return RedirectResponse("/?notice=" + quote("Confirm the reset before clearing the ledger."), status_code=303)
    tenant = boot()
    repository.reset_ledger(str(tenant["id"]), actor="user")
    return RedirectResponse("/?notice=" + quote("Ledger cleared. You can load statements again."), status_code=303)


@app.post("/baseline")
def load_baseline() -> Response:
    tenant = boot()
    tenant_id = str(tenant["id"])
    if repository.list_ledger(tenant_id, 2026, 10):
        notice = "October baseline is already on the ledger."
    else:
        october = sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))
        result = start_run([str(path) for path in october], actor=DEMO_BASELINE_RULE)
        decisions = {str(row["id"]): "approved" for row in result["pending"]}
        resume_run(result["run_id"], decisions, actor=DEMO_BASELINE_RULE)
        notice = f"Posted {len(decisions)} October baseline rows."
    return RedirectResponse(f"/?notice={quote(notice)}", status_code=303)


@app.post("/samples/november")
def load_november() -> Response:
    boot()
    paths = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.is_file()]
    result = start_run(paths, actor="user")
    notice = f"{len(result['pending'])} cards are waiting in the approval queue."
    if result["skipped_files"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse(f"/queue?notice={quote(notice)}", status_code=303)


@app.post("/upload")
async def upload_files(files: list[UploadFile] = File(default=[]), allow_llm: str | None = Form(default=None)) -> Response:
    boot()
    if not files:
        return RedirectResponse("/?notice=" + quote("Choose at least one file."), status_code=303)
    saved = []
    try:
        for upload in files:
            data = await upload.read()
            saved.append(str(save_upload(upload.filename or "upload.csv", data)))
        result = start_run(saved, actor="user", allow_llm=allow_llm == "1" and bool(llm_api_key()))
    except ValueError as exc:
        return RedirectResponse("/?notice=" + quote(str(exc)), status_code=303)
    notice = f"Parsed {len(saved)} file(s). {len(result['pending'])} cards need a decision."
    return RedirectResponse(f"/queue?notice={quote(notice)}", status_code=303)


@app.get("/queue", response_class=HTMLResponse)
def queue_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    pending = repository.list_pending(str(tenant["id"]))
    if not pending:
        body = "<p>Nothing is waiting. Ingest a statement to create cards.</p>"
        return page("Approval queue", body, 0, request.query_params.get("notice", ""))
    cards = []
    for row in pending:
        flags = ", ".join(flag.get("kind", "flag") for flag in (row["flags"] or []))
        suggested = suggested_decision(row)
        approve_checked = "checked" if suggested == "approved" else ""
        reject_checked = "checked" if suggested == "rejected" else ""
        note = f"<p class='muted'>Historical note: {esc(row['rag_note'])}</p>" if row.get("rag_note") else ""
        cards.append(
            f"""
            <article class="card">
              <h2>{esc(row['merchant_raw'])}</h2>
              <p class="muted">{esc(row['account'])} · {esc(row['occurred_at'])} · {esc(row['citation'])}</p>
              <p>{esc(row['amount'])} {esc(row['currency'])} · HKD {esc(row['amount_base'])}
                 at {esc(row['fx_rate'])} ({esc(row['fx_source'])}, {esc(row['fx_source_date'])})</p>
              <p><strong>{esc(row['classification'])}</strong> · confidence {esc(row['confidence'])} · {esc(row['extractor'])}</p>
              <p>{esc(row['classification_reason'])}</p>
              <p class="muted">Flags: {esc(flags or "none")}</p>
              {note}
              <label><input type="radio" name="decision-{esc(row['id'])}" value="approved" {approve_checked}> Approve</label>
              <label><input type="radio" name="decision-{esc(row['id'])}" value="rejected" {reject_checked}> Reject</label>
            </article>
            """
        )
    body = (
        "<p>Approve a card to post it. Duplicates are suggested for rejection so the same spend is not counted twice.</p>"
        f"<form method='post' action='/queue'>{''.join(cards)}<button type='submit'>Submit decisions</button></form>"
    )
    return page("Approval queue", body, len(pending), request.query_params.get("notice", ""))


@app.post("/queue")
async def submit_queue(request: Request) -> Response:
    tenant = boot()
    pending = repository.list_pending(str(tenant["id"]))
    form = await request.form()
    decisions = {}
    for row in pending:
        choice = str(form.get(f"decision-{row['id']}", ""))
        if choice not in {"approved", "rejected"}:
            return RedirectResponse("/queue?notice=" + quote("Every card needs a decision."), status_code=303)
        decisions[str(row["id"])] = choice
    if not pending:
        return RedirectResponse("/queue", status_code=303)
    resume_run(str(pending[0]["run_id"]), decisions, actor="user")
    return RedirectResponse("/report?notice=" + quote("Decisions recorded. Approved rows are on the ledger."), status_code=303)


def month_choices(tenant_id: str) -> list[tuple[int, int]]:
    rows = repository.list_ledger(tenant_id)
    months = sorted({(row["occurred_at"].year, row["occurred_at"].month) for row in rows}, reverse=True)
    return months or [(2026, 11)]


@app.get("/report", response_class=HTMLResponse)
def report_page(request: Request, month: str | None = None) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    months = month_choices(tenant_id)
    labels = [f"{year}-{mon:02d}" for year, mon in months]
    selected = month if month in labels else labels[0]
    year, mon = months[labels.index(selected)]
    current = repository.list_ledger(tenant_id, year, mon)
    pending = repository.list_pending(tenant_id)
    if not current:
        return page("Monthly expense report", "<p>No approved ledger rows for this month yet.</p>", len(pending))
    prior_mon = mon - 1 or 12
    prior_year = year if mon > 1 else year - 1
    report = build_monthly_report(current, repository.list_ledger(tenant_id, prior_year, prior_mon), year, mon)
    options = "".join(
        f"<option value='{label}' {'selected' if label == selected else ''}>{label}</option>" for label in labels
    )
    categories = "".join(f"<li>{esc(name)}: HKD {esc(amount)}</li>" for name, amount in report["categories"].items())
    notes = "".join(f"<li>{esc(note)}</li>" for note in report["observations"])
    body = f"""
    <form method="get" action="/report"><label>Month <select name="month">{options}</select></label> <button type="submit">Show</button></form>
    <div class="row">
      <div class="card"><strong>Expenses</strong><p>HKD {esc(report['expense_total'])}</p></div>
      <div class="card"><strong>Prior month</strong><p>HKD {esc(report['prior_expense_total'])}</p></div>
      <div class="card"><strong>Included rows</strong><p>{esc(report['expense_count'])}</p></div>
    </div>
    <h2>Category breakdown</h2>
    <ul>{categories or "<li>No expense categories yet.</li>"}</ul>
    <h2>Observations</h2>
    <ul>{notes}</ul>
    <p class="muted">{esc(report['disclaimer'])}</p>
    <p><a class="button" href="/report.md?month={esc(selected)}">Download Markdown packet</a>
       <a class="button" href="/report.csv?month={esc(selected)}">Download ledger CSV</a></p>
    """
    return page("Monthly expense report", body, len(pending), request.query_params.get("notice", ""))


def selected_month(month: str | None, tenant_id: str) -> tuple[int, int, str]:
    months = month_choices(tenant_id)
    labels = [f"{year}-{mon:02d}" for year, mon in months]
    selected = month if month in labels else labels[0]
    year, mon = months[labels.index(selected)]
    return year, mon, selected


@app.get("/report.md")
def report_markdown(month: str | None = None) -> Response:
    tenant = boot()
    year, mon, selected = selected_month(month, str(tenant["id"]))
    current = repository.list_ledger(str(tenant["id"]), year, mon)
    prior_mon = mon - 1 or 12
    prior_year = year if mon > 1 else year - 1
    report = build_monthly_report(current, repository.list_ledger(str(tenant["id"]), prior_year, prior_mon), year, mon)
    return Response(report["markdown"], media_type="text/markdown", headers={"Content-Disposition": f"attachment; filename=expense-report-{selected}.md"})


@app.get("/report.csv")
def report_csv(month: str | None = None) -> Response:
    tenant = boot()
    year, mon, selected = selected_month(month, str(tenant["id"]))
    rows = repository.list_ledger(str(tenant["id"]), year, mon)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["occurred_at", "merchant", "amount", "currency", "amount_base", "category", "classification", "citation"])
    for row in rows:
        writer.writerow([
            row["occurred_at"], row["merchant_normalized"], row["amount"], row["currency"],
            row["amount_base"], row["category"], row["classification"], row["citation"],
        ])
    return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=ledger-{selected}.csv"})


@app.get("/ledger", response_class=HTMLResponse)
def ledger_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    rows = repository.list_ledger(str(tenant["id"]))
    pending = repository.list_pending(str(tenant["id"]))
    if not rows:
        return page("Approved ledger", "<p>The ledger is empty until you approve cards.</p>", len(pending))
    table = "".join(
        "<tr>"
        f"<td>{esc(row['occurred_at'])}</td><td>{esc(row['merchant_normalized'])}</td>"
        f"<td>{esc(row['amount'])} {esc(row['currency'])}</td><td>{esc(row['amount_base'])}</td>"
        f"<td>{esc(row['category'])}</td><td>{esc(row['classification'])}</td>"
        f"<td>{esc(row['citation'])}</td><td>{esc(row['version'])}</td>"
        "</tr>"
        for row in rows
    )
    options = "".join(
        f"<option value='{esc(row['id'])}'>{esc(row['occurred_at'])} {esc(row['merchant_normalized'])} ({esc(row['category'])})</option>"
        for row in rows
    )
    body = f"""
    <table><thead><tr><th>When</th><th>Merchant</th><th>Amount</th><th>HKD</th><th>Category</th><th>Class</th><th>Source</th><th>Version</th></tr></thead>
    <tbody>{table}</tbody></table>
    <form class="card" method="post" action="/ledger/correct">
      <h2>Record a correction</h2>
      <p><select name="ledger_id">{options}</select></p>
      <p><select name="category">
        <option>dining</option><option>groceries</option><option>transport</option><option>housing</option>
        <option>utilities</option><option>shopping</option><option>subscriptions</option><option>other</option>
      </select></p>
      <p><input name="reason" placeholder="Reason" required></p>
      <button type="submit">Save correction</button>
    </form>
    <form class="card" method="post" action="/ledger/delete">
      <h2>Delete an approved record</h2>
      <p>The row leaves the ledger and the monthly report. The deletion stays in the audit log. The source file stays marked as ingested until you reset.</p>
      <p><select name="ledger_id">{options}</select></p>
      <p><input name="reason" placeholder="Reason" required></p>
      <button class="danger" type="submit">Delete record</button>
    </form>
    """
    return page("Approved ledger", body, len(pending), request.query_params.get("notice", ""))


@app.post("/ledger/delete")
def delete_ledger(ledger_id: str = Form(), reason: str = Form()) -> Response:
    tenant = boot()
    try:
        repository.delete_ledger_entry(str(tenant["id"]), ledger_id, reason, "user")
    except ValueError as exc:
        return RedirectResponse("/ledger?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/ledger?notice=" + quote("Record deleted. It no longer counts in the report."), status_code=303)


@app.post("/ledger/correct")
def correct_ledger(ledger_id: str = Form(), category: str = Form(), reason: str = Form()) -> Response:
    tenant = boot()
    allowed = {"dining", "groceries", "transport", "housing", "utilities", "shopping", "subscriptions", "other"}
    if category not in allowed:
        return RedirectResponse("/ledger?notice=" + quote("Choose a known category."), status_code=303)
    try:
        repository.record_correction(str(tenant["id"]), ledger_id, category, reason, "user")
    except ValueError as exc:
        return RedirectResponse("/ledger?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/ledger?notice=" + quote("Correction recorded. The original event remains in the audit log."), status_code=303)


@app.get("/audit", response_class=HTMLResponse)
def audit_page() -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    rows = repository.list_audit(str(tenant["id"]))
    pending = repository.list_pending(str(tenant["id"]))
    if not rows:
        return page("Audit log", "<p>No decisions have been recorded yet.</p>", len(pending))
    table = "".join(
        f"<tr><td>{esc(row['created_at'])}</td><td>{esc(row['action'])}</td><td>{esc(row['entity_type'])}</td>"
        f"<td>{esc(row['actor'])}</td><td>{esc(row['detail'])}</td></tr>"
        for row in rows
    )
    body = f"<table><thead><tr><th>When</th><th>Action</th><th>Entity</th><th>Actor</th><th>Detail</th></tr></thead><tbody>{table}</tbody></table>"
    return page("Audit log", body, len(pending))
