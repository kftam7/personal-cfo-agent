from __future__ import annotations

import csv
import html
import io
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from core.config import DEMO_BASELINE_RULE, MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, SAMPLES_DIR, llm_api_key
from core.graph import resume_run, start_run
from core.pipeline import suggested_decision
from core.money import money
from core.uploads import save_upload
from core.viewer import verified_viewer
from db import repository
from phase1.report import build_monthly_report
from phase2.graph import decide as decide_wealth
from phase2.graph import start_run as start_wealth_run
from phase2.report import build_wealth_report
from phase2.service import DEMO_WEALTH_BASELINE
from ui.dashboard import render_report_dashboard
from ui.wealth import render_wealth_report

app = FastAPI(title="Ledger Desk")

NAV = [
    ("/", "Ingest"),
    ("/queue", "Approval queue"),
    ("/report", "Monthly report"),
    ("/wealth", "Wealth"),
    ("/wealth/report", "Wealth report"),
    ("/ledger", "Ledger"),
    ("/audit", "Audit log"),
]


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def waiting_count(tenant_id: str) -> int:
    return len(repository.list_pending(tenant_id)) + len(repository.list_wealth_pending(tenant_id))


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


def page(title: str, body: str, pending_count: int, notice: str = "", show_title: bool = True) -> HTMLResponse:
    links = "".join(f'<a href="{href}">{label}</a>' for href, label in NAV)
    banner = f'<p class="notice">{esc(notice)}</p>' if notice else ""
    heading = f"<h1>{esc(title)}</h1>" if show_title else ""
    document = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)} · Ledger Desk</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #eef3f9;
      --ink: #152033;
      --muted: #5d6b80;
      --card: #ffffff;
      --line: #e2e8f2;
      --blue: #2f6fed;
      --navy: #17325c;
      --green: #148a5b;
      --red: #d64545;
      --shadow: 0 10px 30px rgba(23, 50, 92, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font: 16px/1.5 "Segoe UI", "Helvetica Neue", sans-serif;
      background:
        radial-gradient(circle at top right, rgba(47, 111, 237, 0.12), transparent 28rem),
        var(--bg);
      color: var(--ink);
    }}
    header {{
      position: sticky; top: 0; z-index: 2;
      backdrop-filter: blur(14px);
      background: rgba(255,255,255,0.86);
      border-bottom: 1px solid var(--line);
    }}
    .bar, main {{ max-width: 1180px; margin: 0 auto; padding: 1rem 1.2rem; }}
    .bar {{ display: flex; flex-wrap: wrap; gap: 0.8rem 1.2rem; align-items: center; }}
    .brand {{ font-weight: 750; letter-spacing: -0.03em; color: var(--navy); text-decoration: none; }}
    nav {{ display: flex; flex-wrap: wrap; gap: 0.4rem; }}
    nav a {{
      color: var(--navy); text-decoration: none; padding: 0.35rem 0.7rem; border-radius: 999px;
      background: #f3f6fb;
    }}
    nav a:hover {{ background: #e5edf9; }}
    .waiting {{ margin-left: auto; color: var(--muted); font-size: 0.92rem; }}
    main {{ padding-top: 1.4rem; padding-bottom: 3rem; }}
    h1 {{ letter-spacing: -0.04em; margin: 0 0 0.8rem; }}
    h2 {{ margin: 0 0 0.8rem; letter-spacing: -0.03em; }}
    a {{ color: var(--blue); }}
    .card, .panel, .kpi, .flag {{
      background: var(--card); border: 1px solid var(--line); border-radius: 18px;
      box-shadow: var(--shadow);
    }}
    .card {{ padding: 1.1rem 1.15rem; margin: 0.9rem 0; }}
    .muted {{ color: var(--muted); }}
    .notice {{ background: #e8f6ef; border: 1px solid #cfe8da; color: #145c3c; padding: 0.8rem 1rem; border-radius: 14px; }}
    button, .button {{
      background: var(--navy); color: white; border: 0; border-radius: 12px;
      padding: 0.65rem 0.95rem; text-decoration: none; display: inline-block; cursor: pointer;
      font: inherit;
    }}
    .button.secondary {{ background: #e7eef8; color: var(--navy); }}
    button.danger {{ background: #9d2f2f; }}
    select, input, button {{ max-width: 100%; }}
    input[type="file"], input:not([type]), input[type="text"], select {{
      width: 100%; border: 1px solid var(--line); border-radius: 12px; padding: 0.55rem 0.7rem; background: #fbfcfe;
    }}
    input[type="checkbox"], input[type="radio"] {{ width: auto; }}
    table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 16px; overflow: hidden; box-shadow: var(--shadow); }}
    th, td {{ text-align: left; padding: 0.7rem 0.75rem; border-bottom: 1px solid var(--line); vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 650; font-size: 0.86rem; }}
    .row {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
    .row > * {{ flex: 1 1 260px; }}
    .report-hero, .hero-actions, .kpis, .chart-grid, .flag-grid, .donut-wrap, .bar-row, .downloads {{
      display: flex; gap: 1rem;
    }}
    .report-hero {{ justify-content: space-between; align-items: end; margin-bottom: 1rem; }}
    .eyebrow {{ margin: 0; color: var(--blue); font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; font-size: 0.75rem; }}
    .report-hero h1 {{ font-size: 2rem; margin: 0.15rem 0; }}
    .hero-meta {{ display: flex; flex-wrap: wrap; gap: 0.6rem; margin: 0; color: var(--muted); }}
    .hero-meta span, .phase {{ background: white; border: 1px solid var(--line); border-radius: 999px; padding: 0.25rem 0.7rem; }}
    .hero-actions {{ align-items: center; }}
    .hero-actions form {{ display: flex; gap: 0.4rem; align-items: center; }}
    .hero-actions select {{ width: auto; }}
    .phase {{ color: var(--blue); font-weight: 700; }}
    .kpis {{ flex-wrap: wrap; margin-bottom: 1rem; }}
    .kpi {{ flex: 1 1 220px; padding: 1rem; display: flex; gap: 0.8rem; align-items: center; }}
    .kpi p, .kpi small {{ margin: 0; color: var(--muted); }}
    .kpi strong {{ display: block; font-size: 1.45rem; letter-spacing: -0.04em; }}
    .kpi-icon {{
      width: 2.6rem; height: 2.6rem; border-radius: 14px; display: grid; place-items: center;
      color: white; font-weight: 700; flex: 0 0 auto;
    }}
    .kpi-icon.blue {{ background: var(--blue); }}
    .kpi-icon.green {{ background: var(--green); }}
    .kpi-icon.red {{ background: var(--red); }}
    .kpi-icon.navy {{ background: var(--navy); }}
    .chart-grid {{ flex-wrap: wrap; margin-bottom: 1rem; }}
    .panel {{ padding: 1.1rem; }}
    .chart-grid .panel {{ flex: 1 1 320px; }}
    .trend-panel {{ margin-bottom: 1rem; }}
    .bar-row {{ display: grid; grid-template-columns: 9.2rem minmax(3.5rem, 1fr) 6.5rem 5.6rem; align-items: center; gap: 0.55rem; margin: 0.55rem 0; }}
    .bar-row strong {{ text-align: right; white-space: nowrap; }}
    .bar-track {{ height: 0.7rem; background: #edf1f7; border-radius: 999px; overflow: hidden; }}
    .bar-track i {{ display: block; height: 100%; border-radius: inherit; }}
    .donut-wrap {{ align-items: center; flex-wrap: wrap; }}
    .donut-wrap svg {{ width: 180px; }}
    .donut-total {{ font-size: 13px; font-weight: 700; fill: var(--ink); }}
    .donut-sub {{ font-size: 11px; fill: var(--muted); }}
    .legend {{ list-style: none; padding: 0; margin: 0; }}
    .legend li {{ display: flex; gap: 0.45rem; align-items: center; margin: 0.25rem 0; }}
    .legend i {{ width: 0.7rem; height: 0.7rem; border-radius: 99px; display: inline-block; }}
    .trend, .wealth-trend {{ width: 100%; height: auto; }}
    .wealth-trend line {{ stroke: #8b95a7; }}
    .trend polyline {{ fill: none; stroke: var(--blue); stroke-width: 3; }}
    .trend circle {{ fill: white; stroke: var(--blue); stroke-width: 3; }}
    .trend text {{ fill: var(--muted); font-size: 13px; }}
    .trend .trend-value {{ fill: var(--navy); font-weight: 700; font-size: 13px; }}
    .trend-list {{ display: none; list-style: none; padding: 0; margin: 0.4rem 0 0; }}
    .trend-list li {{ display: flex; justify-content: space-between; padding: 0.35rem 0; border-bottom: 1px solid var(--line); }}
    .flag-grid {{ flex-wrap: wrap; }}
    .flag {{ flex: 1 1 220px; padding: 1rem; }}
    .flag h3 {{ margin-top: 0; }}
    .flag.warn {{ border-color: #f0c9c9; }}
    .downloads {{ flex-wrap: wrap; }}
    @media (max-width: 760px) {{
      table {{ display: block; overflow-x: auto; white-space: nowrap; }}
      .report-hero, .hero-actions {{ flex-direction: column; align-items: stretch; }}
      .bar-row {{ grid-template-columns: 1fr auto auto; }}
      .bar-row span {{ grid-column: 1; grid-row: 1; }}
      .bar-row strong {{ grid-column: 2; grid-row: 1; }}
      .bar-row small {{ grid-column: 3; grid-row: 1; }}
      .bar-track {{ grid-column: 1 / -1; grid-row: 2; height: 0.85rem; }}
      .trend {{ display: none; }}
      .trend-list {{ display: block; }}
      .waiting {{ margin-left: 0; }}
    }}
  </style>
</head>
<body>
  <header>
    <div class="bar">
      <a class="brand" href="/">Ledger Desk</a>
      <nav>{links}</nav>
      <span class="waiting">{pending_count} waiting</span>
    </div>
  </header>
  <main>
    {heading}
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
      <p>CSV, WeChat Excel, PDF, or receipt image, up to 8 files and 5 MB each. Re-uploading the same bytes is ignored.</p>
      <input type="file" name="files" multiple accept=".csv,.xlsx,.pdf,.png,.jpg,.jpeg">
      {llm}
      <p><button type="submit">Parse uploaded files</button></p>
    </form>
    <form class="card" method="post" action="/reset">
      <h2>Reset data</h2>
      <p>Clears uploaded statements, both approval queues, the ledger, wealth snapshots, and the audit log so you can try again. FX rates, merchant notes, and allocation targets stay.</p>
      <label><input type="checkbox" name="confirm" value="1" required> I want to clear this ledger</label>
      <p><button class="danger" type="submit">Reset all data</button></p>
    </form>
    """
    return page("Bring in statements", body, waiting_count(str(tenant["id"])), request.query_params.get("notice", ""))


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
    if len(files) > MAX_UPLOAD_FILES:
        return RedirectResponse(
            "/?notice=" + quote(f"Upload at most {MAX_UPLOAD_FILES} files at a time."),
            status_code=303,
        )
    saved = []
    try:
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            saved.append(str(save_upload(upload.filename or "upload.csv", data)))
        result = start_run(saved, actor="user", allow_llm=allow_llm == "1" and bool(llm_api_key()))
    except ValueError as exc:
        return RedirectResponse("/?notice=" + quote(str(exc)), status_code=303)
    except Exception:
        return RedirectResponse(
            "/?notice=" + quote("The statements could not be parsed. Try the upload again."),
            status_code=303,
        )
    notice = f"Parsed {len(saved)} file(s). {len(result['pending'])} cards need a decision."
    if result["skipped_files"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse(f"/queue?notice={quote(notice)}", status_code=303)


@app.get("/queue", response_class=HTMLResponse)
def queue_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    pending = repository.list_pending(str(tenant["id"]))
    if not pending:
        body = "<p>Nothing is waiting. Ingest a statement to create cards.</p>"
        return page("Approval queue", body, waiting_count(str(tenant["id"])), request.query_params.get("notice", ""))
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
    return page("Approval queue", body, waiting_count(str(tenant["id"])), request.query_params.get("notice", ""))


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
        return page("Monthly expense report", "<p>No approved ledger rows for this month yet.</p>", waiting_count(str(tenant["id"])))
    prior_mon = mon - 1 or 12
    prior_year = year if mon > 1 else year - 1
    report = build_monthly_report(current, repository.list_ledger(tenant_id, prior_year, prior_mon), year, mon)
    options = "".join(
        f"<option value='{label}' {'selected' if label == selected else ''}>{label}</option>" for label in labels
    )
    month_form = (
        f"<form method='get' action='/report'><label>Month <select name='month'>{options}</select></label> "
        "<button type='submit'>Show</button></form>"
    )
    trend = []
    cursor_year, cursor_month = year, mon
    history = []
    for _ in range(4):
        history.append((cursor_year, cursor_month))
        cursor_month -= 1
        if cursor_month == 0:
            cursor_month = 12
            cursor_year -= 1
    for hist_year, hist_month in reversed(history):
        month_rows = repository.list_ledger(tenant_id, hist_year, hist_month)
        if not month_rows:
            continue
        month_report = build_monthly_report(month_rows, [], hist_year, hist_month)
        trend.append((f"{hist_year}-{hist_month:02d}", money(month_report["expense_total"])))
    body = render_report_dashboard(
        report,
        current,
        repository.list_proposals(tenant_id),
        trend,
        month_form,
        selected,
    )
    return page("Monthly expense report", body, waiting_count(str(tenant["id"])), request.query_params.get("notice", ""), show_title=False)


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
        return page("Approved ledger", "<p>The ledger is empty until you approve cards.</p>", waiting_count(str(tenant["id"])))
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
    return page("Approved ledger", body, waiting_count(str(tenant["id"])), request.query_params.get("notice", ""))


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
        return page("Audit log", "<p>No decisions have been recorded yet.</p>", waiting_count(str(tenant["id"])))
    table = "".join(
        f"<tr><td>{esc(row['created_at'])}</td><td>{esc(row['action'])}</td><td>{esc(row['entity_type'])}</td>"
        f"<td>{esc(row['actor'])}</td><td>{esc(row['detail'])}</td></tr>"
        for row in rows
    )
    body = f"<table><thead><tr><th>When</th><th>Action</th><th>Entity</th><th>Actor</th><th>Detail</th></tr></thead><tbody>{table}</tbody></table>"
    return page("Audit log", body, waiting_count(str(tenant["id"])))


def _wealth_paths(folder_name: str) -> list[str]:
    folder = SAMPLES_DIR / "wealth"
    return [str(path) for path in sorted(folder.glob(folder_name))]


@app.get("/wealth", response_class=HTMLResponse)
def wealth_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    pending = repository.list_wealth_pending(tenant_id)
    snapshots = repository.list_snapshots(tenant_id)
    cards = "".join(
        f"<article class='card'><h2>{esc(row['account'])} · {esc(row['as_of'])}</h2>"
        f"<p>Market value HK${esc(row['payload']['market_value_base'])}</p>"
        f"<p>Unrealized P&amp;L HK${esc(row['payload']['unrealized_pnl_base'])}</p>"
        f"<p class='muted'>{esc('; '.join(row['payload'].get('flags') or []) or 'No quantity mismatches.')}</p>"
        f"<form method='post' action='/wealth/decide'>"
        f"<input type='hidden' name='proposal_id' value='{esc(row['id'])}'>"
        f"<label><input type='radio' name='decision' value='approved' checked> Approve snapshot</label> "
        f"<label><input type='radio' name='decision' value='rejected'> Reject</label> "
        f"<button type='submit'>Submit decision</button></form></article>"
        for row in pending
    )
    history = "".join(
        f"<li>{esc(row['as_of'])} · {esc(row['account'])} · HK${esc(row['market_value_base'])}</li>"
        for row in snapshots
    ) or "<li>No approved snapshot yet.</li>"
    body = f"""
    <p>Brokerage CSVs are checked in Python and stored as a snapshot only after you approve them. Base currency is HKD.</p>
    <div class="row">
      <form class="card" method="post" action="/wealth/baseline">
        <h2>October wealth baseline</h2>
        <p>Loads the sample Futu snapshot for 31 October 2026 so November returns have a starting value. This uses the explicit demo baseline rule.</p>
        <button type="submit">Load October wealth baseline</button>
      </form>
      <form class="card" method="post" action="/wealth/samples/november">
        <h2>November brokerage sample</h2>
        <p>Includes a Tencent purchase, a dividend, a fee, and updated prices. The snapshot waits for your approval.</p>
        <button type="submit">Load November brokerage sample</button>
      </form>
    </div>
    <form class="card" method="post" action="/wealth/upload" enctype="multipart/form-data">
      <h2>Upload brokerage CSV</h2>
      <p>Use columns row_type, as_of, account, symbol, name, asset_class, side, quantity, price, cost_price, amount, currency, fee. Row types: holding, cash, trade, dividend, fee, deposit, withdrawal.</p>
      <input type="file" name="files" multiple accept=".csv">
      <p><button type="submit">Parse brokerage files</button></p>
    </form>
    <section class="card">
      <h2>Waiting for approval</h2>
      {cards or "<p>No wealth cards are waiting.</p>"}
    </section>
    <section class="card">
      <h2>Approved snapshots</h2>
      <ul>{history}</ul>
    </section>
    """
    return page("Wealth", body, waiting_count(tenant_id), request.query_params.get("notice", ""))


@app.post("/wealth/baseline")
def load_wealth_baseline() -> Response:
    tenant = boot()
    paths = _wealth_paths("2026-10-*.csv")
    if repository.list_snapshots(str(tenant["id"])):
        notice = "A wealth snapshot is already stored. Reset data if you want to load the baseline again."
    else:
        result = start_wealth_run(paths, actor=DEMO_WEALTH_BASELINE, auto_approve=True)
        notice = "Posted the October wealth snapshot."
        if result["skipped"]:
            notice = "October wealth baseline was already ingested."
    return RedirectResponse("/wealth?notice=" + quote(notice), status_code=303)


@app.post("/wealth/samples/november")
def load_wealth_november() -> Response:
    boot()
    result = start_wealth_run(_wealth_paths("2026-11-*.csv"), actor="user")
    notice = f"{len(result['created'])} wealth card is waiting for approval."
    if result["skipped"]:
        notice = "The November brokerage sample was already ingested."
    return RedirectResponse("/wealth?notice=" + quote(notice), status_code=303)


@app.post("/wealth/upload")
async def upload_wealth(files: list[UploadFile] = File(default=[])) -> Response:
    boot()
    if not files:
        return RedirectResponse("/wealth?notice=" + quote("Choose at least one brokerage CSV."), status_code=303)
    if len(files) > MAX_UPLOAD_FILES:
        return RedirectResponse("/wealth?notice=" + quote(f"Upload at most {MAX_UPLOAD_FILES} files at a time."), status_code=303)
    saved = []
    try:
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            saved.append(str(save_upload(upload.filename or "brokerage.csv", data)))
        result = start_wealth_run(saved, actor="user")
    except ValueError as exc:
        return RedirectResponse("/wealth?notice=" + quote(str(exc)), status_code=303)
    except Exception:
        return RedirectResponse("/wealth?notice=" + quote("The brokerage file could not be parsed."), status_code=303)
    notice = f"{len(result['created'])} wealth card(s) need a decision."
    if result["skipped"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse("/wealth?notice=" + quote(notice), status_code=303)


@app.post("/wealth/decide")
def decide_wealth_card(proposal_id: str = Form(), decision: str = Form()) -> Response:
    boot()
    try:
        decide_wealth(proposal_id, decision, actor="user")
    except ValueError as exc:
        return RedirectResponse("/wealth?notice=" + quote(str(exc)), status_code=303)
    notice = "Snapshot approved." if decision == "approved" else "Wealth card rejected."
    target = "/wealth/report" if decision == "approved" else "/wealth"
    return RedirectResponse(target + "?notice=" + quote(notice), status_code=303)


def _wealth_report_context(tenant_id: str, target: str | None, years: str | None, contribution: str | None):
    snapshots = repository.list_snapshots(tenant_id)
    if not snapshots:
        return None
    current = snapshots[-1]
    prior = snapshots[-2] if len(snapshots) > 1 else None
    payload = current.get("payload") or {}
    view = dict(current)
    view["external_flow_base"] = payload.get("external_flow_base") or "0"
    holdings = repository.list_holdings(str(current["id"]))
    report = build_wealth_report(
        view,
        holdings,
        prior,
        repository.allocation_targets(tenant_id),
        money(target or "500000"),
        int(years or 15),
        money(contribution or "3000"),
    )
    return report, holdings


@app.get("/wealth/report", response_class=HTMLResponse)
def wealth_report_page(request: Request, target: str | None = None, years: str | None = None, contribution: str | None = None) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    try:
        context = _wealth_report_context(tenant_id, target, years, contribution)
    except Exception as exc:
        return page("Wealth report", f"<p>{esc(str(exc))}</p>", waiting_count(tenant_id))
    if context is None:
        return page("Wealth report", "<p>No approved snapshot yet. Load a brokerage statement on the Wealth page.</p>", waiting_count(tenant_id))
    report, holdings = context
    form = (
        "<form method='get' action='/wealth/report'>"
        f"<label>Target <input name='target' value='{esc(report['target_value'])}'></label> "
        f"<label>Years <input name='years' value='{esc(report['years'])}'></label> "
        f"<label>Monthly addition <input name='contribution' value='{esc(report['monthly_contribution'])}'></label> "
        "<button type='submit'>Show</button></form>"
    )
    body = render_wealth_report(report, holdings, form)
    return page("Wealth report", body, waiting_count(tenant_id), request.query_params.get("notice", ""), show_title=False)


@app.get("/wealth/report.md")
def wealth_report_markdown() -> Response:
    tenant = boot()
    context = _wealth_report_context(str(tenant["id"]), None, None, None)
    if context is None:
        return Response("No approved snapshot yet.", media_type="text/plain")
    report, _holdings = context
    repository.save_wealth_report(str(tenant["id"]), report["as_of"], report, report["markdown"])
    return Response(report["markdown"], media_type="text/markdown", headers={"Content-Disposition": "attachment; filename=wealth-report.md"})


@app.get("/wealth/report.csv")
def wealth_report_csv() -> Response:
    tenant = boot()
    snapshots = repository.list_snapshots(str(tenant["id"]))
    if not snapshots:
        return Response("No approved snapshot yet.", media_type="text/plain")
    rows = repository.list_holdings(str(snapshots[-1]["id"]))
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["symbol", "name", "asset_class", "quantity", "price", "cost_price", "currency", "market_value_base", "cost_basis_base"])
    for row in rows:
        writer.writerow([row["symbol"], row["name"], row["asset_class"], row["quantity"], row["price"], row["cost_price"], row["currency"], row["market_value_base"], row["cost_basis_base"]])
    return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=wealth-holdings.csv"})

