from __future__ import annotations

import csv
import html
import io
import logging
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from core.config import DEMO_BASELINE_RULE, MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, SAMPLES_DIR, llm_api_key
from core.graph import resume_expense_run, start_expense_run
from core.pipeline import suggested_decision
from core.money import cents, money
from core.targets import expense_year_to_date, target_gap
from core.uploads import safe_upload_name, save_upload
from core.viewer import verified_viewer
from db import repository
from expenses.report import build_monthly_report
from wealth.graph import decide_wealth_proposal as decide_wealth
from wealth.graph import start_wealth_review
from wealth.report import build_wealth_report
from wealth.service import DEMO_WEALTH_BASELINE, start_wealth_uploads
from ui.dashboard import render_report_dashboard
from ui.wealth import render_wealth_report

app = FastAPI(title="Ledger Desk")

EXPENSE_NAV = [
    ("/", "Home"),
    ("/expenses", "Ingest"),
    ("/expenses/queue", "Approval queue"),
    ("/expenses/report", "Monthly report"),
    ("/expenses/ledger", "Ledger"),
    ("/expenses/audit", "Audit log"),
]
WEALTH_NAV = [
    ("/", "Home"),
    ("/wealth", "Ingest"),
    ("/wealth/queue", "Approval queue"),
    ("/wealth/report", "Wealth report"),
    ("/wealth/ledger", "Ledger"),
    ("/wealth/audit", "Audit log"),
]
HOME_NAV = [("/", "Home")]


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def waiting_count(tenant_id: str, section: str = "") -> int:
    expenses = len(repository.list_pending(tenant_id))
    wealth = len(repository.list_wealth_pending(tenant_id))
    if section == "expenses":
        return expenses
    if section == "wealth":
        return wealth
    return expenses + wealth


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


def page(
    title: str,
    body: str,
    pending_count: int,
    notice: str = "",
    show_title: bool = True,
    section: str = "",
) -> HTMLResponse:
    nav = EXPENSE_NAV if section == "expenses" else WEALTH_NAV if section == "wealth" else HOME_NAV
    links = "".join(f'<a href="{href}">{label}</a>' for href, label in nav)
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
    .choice-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }}
    .choice {{ display: block; padding: 1.4rem 1.3rem; color: inherit; text-decoration: none; }}
    .choice h2 {{ margin-bottom: 0.4rem; }}
    .choice p {{ margin: 0; color: var(--muted); }}
    .target-gap {{ margin: 0.9rem 0; }}
    @media (max-width: 760px) {{ .choice-grid {{ grid-template-columns: 1fr; }} }}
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
    .hero-meta span, .desk-label {{ background: white; border: 1px solid var(--line); border-radius: 999px; padding: 0.25rem 0.7rem; }}
    .hero-actions {{ align-items: center; }}
    .hero-actions form {{ display: flex; gap: 0.4rem; align-items: center; }}
    .hero-actions select {{ width: auto; }}
    .desk-label {{ color: var(--blue); font-weight: 700; }}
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


def target_form(section: str, year: int, current) -> str:
    value = "" if current is None else esc(cents(current))
    label = "Yearly expense target" if section == "expenses" else "Yearly wealth target"
    hint = (
        "Spending budget for the year, in HKD. You can change it during the year."
        if section == "expenses"
        else "Portfolio value you want by year end, in HKD. You can change it during the year."
    )
    return f"""
    <form class="card" method="post" action="/{section}/target">
      <h2>{label}</h2>
      <p>{hint}</p>
      <p><label>Year <input name="year" value="{year}" inputmode="numeric"></label></p>
      <p><label>Target HKD <input name="amount" value="{value}" inputmode="decimal" required></label></p>
      <button type="submit">Save yearly target</button>
    </form>
    """


def expense_gap_panel(year: int, month: int, ytd, target) -> str:
    gap = target_gap(ytd, target)
    if gap is None:
        return (
            f"<section class='card target-gap'><h2>{year} expense target</h2>"
            "<p>Set a yearly expense target to see the difference against year-to-date spend.</p></section>"
        )
    if gap["status"] == "under":
        note = f"HK${esc(gap['gap'])} still available under the yearly target."
    elif gap["status"] == "over":
        note = f"HK${esc(gap['gap'])} over the yearly target."
    else:
        note = "Year-to-date spend matches the yearly target."
    return f"""
    <section class="card target-gap">
      <h2>{year} expense target</h2>
      <p>Year-to-date spend through month {month}: HK${esc(gap['actual'])}</p>
      <p>Yearly target: HK${esc(gap['target'])}</p>
      <p><strong>Difference: HK${esc(gap['difference'])}</strong></p>
      <p class="muted">{note} Difference is the yearly target minus year-to-date spend.</p>
    </section>
    """


def wealth_gap_panel(year: int, market, target) -> str:
    gap = target_gap(market, target)
    if gap is None:
        return (
            f"<section class='card target-gap'><h2>{year} wealth target</h2>"
            "<p>Set a yearly wealth target to see the difference against the latest approved snapshot.</p></section>"
        )
    if gap["status"] == "under":
        note = f"HK${esc(gap['gap'])} short of the yearly wealth target."
    elif gap["status"] == "over":
        note = f"HK${esc(gap['gap'])} above the yearly wealth target."
    else:
        note = "The latest snapshot matches the yearly wealth target."
    return f"""
    <section class="card target-gap">
      <h2>{year} wealth target</h2>
      <p>Latest approved market value: HK${esc(gap['actual'])}</p>
      <p>Yearly target: HK${esc(gap['target'])}</p>
      <p><strong>Difference: HK${esc(gap['difference'])}</strong></p>
      <p class="muted">{note} Difference is the yearly target minus the latest market value.</p>
    </section>
    """


def parse_target(year_text: str, amount_text: str) -> tuple[int, object]:
    year = int(str(year_text).strip())
    amount = money(str(amount_text).replace(",", "").strip())
    return year, amount


@app.get("/", response_class=HTMLResponse)
def home_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    expense_waiting = waiting_count(tenant_id, "expenses")
    wealth_waiting = waiting_count(tenant_id, "wealth")
    body = f"""
    <p>Choose a desk. Expenses and wealth keep separate reports, ledgers, approval queues, and audit logs.</p>
    <div class="choice-grid">
      <a class="card choice" href="/expenses">
        <h2>Expenses</h2>
        <p>Statements, receipts, the expense ledger, and the monthly expense report. {expense_waiting} waiting.</p>
      </a>
      <a class="card choice" href="/wealth">
        <h2>Wealth</h2>
        <p>Brokerage snapshots, holdings, performance, and the wealth report. {wealth_waiting} waiting.</p>
      </a>
    </div>
    """
    return page("Choose a desk", body, waiting_count(tenant_id), request.query_params.get("notice", ""))


@app.get("/expenses", response_class=HTMLResponse)
def ingest_page(request: Request) -> HTMLResponse:
    try:
        tenant = boot()
    except Exception as exc:
        return fail(str(exc))
    tenant_id = str(tenant["id"])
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
      <form class="card" method="post" action="/expenses/baseline">
        <h2>October baseline</h2>
        <p>Loads the prior month so November price checks have history. This uses the explicit demo baseline rule.</p>
        <button type="submit">Load October baseline</button>
      </form>
      <form class="card" method="post" action="/expenses/samples/november">
        <h2>November samples</h2>
        <p>Includes a wallet transfer, a receipt that matches a card charge, price increases, an installment, and CNY spend.</p>
        <button type="submit">Load November sample statements</button>
      </form>
    </div>
    <form class="card" method="post" action="/expenses/upload" enctype="multipart/form-data">
      <h2>Upload statements</h2>
      <p>CSV, WeChat Excel, PDF, or receipt image, up to 8 files and 5 MB each. Re-uploading the same bytes is ignored.</p>
      <input type="file" name="files" multiple accept=".csv,.xlsx,.pdf,.png,.jpg,.jpeg">
      {llm}
      <p><button type="submit">Parse uploaded files</button></p>
    </form>
    {target_form("expenses", 2026, repository.get_yearly_target(tenant_id, 2026, "expense"))}
    <form class="card" method="post" action="/expenses/reset">
      <h2>Reset expense data</h2>
      <p>Clears expense statements, the expense approval queue, the expense ledger, and the expense audit log. Wealth data stays. The yearly expense target stays so you can adjust it later.</p>
      <label><input type="checkbox" name="confirm" value="1" required> I want to clear expense data</label>
      <p><button class="danger" type="submit">Reset expense data</button></p>
    </form>
    """
    return page(
        "Bring in expense statements",
        body,
        waiting_count(tenant_id, "expenses"),
        request.query_params.get("notice", ""),
        section="expenses",
    )


@app.post("/expenses/reset")
def reset_expense_data(confirm: str | None = Form(default=None)) -> Response:
    if confirm != "1":
        return RedirectResponse("/expenses?notice=" + quote("Confirm the reset before clearing expense data."), status_code=303)
    tenant = boot()
    repository.reset_expenses(str(tenant["id"]), actor="user")
    return RedirectResponse("/expenses?notice=" + quote("Expense data cleared. Wealth data was left in place."), status_code=303)


@app.post("/expenses/target")
def save_expense_target(year: str = Form(), amount: str = Form()) -> Response:
    tenant = boot()
    try:
        target_year, target_amount = parse_target(year, amount)
        repository.set_yearly_target(str(tenant["id"]), target_year, "expense", target_amount, "user")
    except (ValueError, ArithmeticError) as exc:
        return RedirectResponse("/expenses?notice=" + quote(str(exc)), status_code=303)
    destination = "/expenses/report" if repository.list_ledger(str(tenant["id"])) else "/expenses"
    return RedirectResponse(destination + "?notice=" + quote(f"Yearly expense target for {target_year} saved."), status_code=303)


@app.post("/expenses/baseline")
def load_baseline() -> Response:
    tenant = boot()
    tenant_id = str(tenant["id"])
    if repository.list_ledger(tenant_id, 2026, 10):
        notice = "October baseline is already on the ledger."
    else:
        october = sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))
        result = start_expense_run([str(path) for path in october], actor=DEMO_BASELINE_RULE)
        decisions = {str(row["id"]): "approved" for row in result["pending"]}
        resume_expense_run(result["run_id"], decisions, actor=DEMO_BASELINE_RULE)
        notice = f"Posted {len(decisions)} October baseline rows."
    return RedirectResponse(f"/expenses?notice={quote(notice)}", status_code=303)


@app.post("/expenses/samples/november")
def load_november() -> Response:
    boot()
    paths = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.is_file()]
    result = start_expense_run(paths, actor="user")
    notice = f"{len(result['pending'])} cards are waiting in the approval queue."
    if result["skipped_files"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse(f"/expenses/queue?notice={quote(notice)}", status_code=303)


@app.post("/expenses/upload")
async def upload_files(files: list[UploadFile] = File(default=[]), allow_llm: str | None = Form(default=None)) -> Response:
    boot()
    if not files:
        return RedirectResponse("/expenses?notice=" + quote("Choose at least one file."), status_code=303)
    if len(files) > MAX_UPLOAD_FILES:
        return RedirectResponse(
            "/expenses?notice=" + quote(f"Upload at most {MAX_UPLOAD_FILES} files at a time."),
            status_code=303,
        )
    saved = []
    try:
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            saved.append(str(save_upload(upload.filename or "upload.csv", data)))
        result = start_expense_run(saved, actor="user", allow_llm=allow_llm == "1" and bool(llm_api_key()))
    except ValueError as exc:
        return RedirectResponse("/expenses?notice=" + quote(str(exc)), status_code=303)
    except Exception:
        return RedirectResponse(
            "/expenses?notice=" + quote("The statements could not be parsed. Try the upload again."),
            status_code=303,
        )
    notice = f"Parsed {len(saved)} file(s). {len(result['pending'])} cards need a decision."
    if result["skipped_files"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse(f"/expenses/queue?notice={quote(notice)}", status_code=303)


@app.get("/queue")
def queue_redirect() -> Response:
    return RedirectResponse("/expenses/queue", status_code=303)


@app.get("/expenses/queue", response_class=HTMLResponse)
def queue_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    pending = repository.list_pending(str(tenant["id"]))
    if not pending:
        body = "<p>Nothing is waiting. Ingest a statement to create cards.</p>"
        return page("Expense approval queue", body, waiting_count(str(tenant["id"]), "expenses"), request.query_params.get("notice", ""), section="expenses")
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
        f"<form method='post' action='/expenses/queue'>{''.join(cards)}<button type='submit'>Submit decisions</button></form>"
    )
    return page("Expense approval queue", body, waiting_count(str(tenant["id"]), "expenses"), request.query_params.get("notice", ""), section="expenses")


@app.post("/queue")
@app.post("/expenses/queue")
async def submit_queue(request: Request) -> Response:
    tenant = boot()
    pending = repository.list_pending(str(tenant["id"]))
    form = await request.form()
    decisions = {}
    for row in pending:
        choice = str(form.get(f"decision-{row['id']}", ""))
        if choice not in {"approved", "rejected"}:
            return RedirectResponse("/expenses/queue?notice=" + quote("Every card needs a decision."), status_code=303)
        decisions[str(row["id"])] = choice
    if not pending:
        return RedirectResponse("/expenses/queue", status_code=303)
    resume_expense_run(str(pending[0]["run_id"]), decisions, actor="user")
    return RedirectResponse("/expenses/report?notice=" + quote("Decisions recorded. Approved rows are on the expense ledger."), status_code=303)


def month_choices(tenant_id: str) -> list[tuple[int, int]]:
    rows = repository.list_ledger(tenant_id)
    months = sorted({(row["occurred_at"].year, row["occurred_at"].month) for row in rows}, reverse=True)
    return months or [(2026, 11)]


@app.get("/report")
def report_redirect(month: str | None = None) -> Response:
    suffix = f"?month={quote(month)}" if month else ""
    return RedirectResponse("/expenses/report" + suffix, status_code=303)


@app.get("/expenses/report", response_class=HTMLResponse)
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
    ytd = expense_year_to_date(repository.list_ledger_year(tenant_id, year, mon))
    gap_panel = expense_gap_panel(year, mon, ytd, repository.get_yearly_target(tenant_id, year, "expense"))
    if not current:
        return page(
            "Monthly expense report",
            gap_panel + "<p>No approved ledger rows for this month yet.</p>",
            waiting_count(tenant_id, "expenses"),
            section="expenses",
        )
    prior_mon = mon - 1 or 12
    prior_year = year if mon > 1 else year - 1
    report = build_monthly_report(current, repository.list_ledger(tenant_id, prior_year, prior_mon), year, mon)
    options = "".join(
        f"<option value='{label}' {'selected' if label == selected else ''}>{label}</option>" for label in labels
    )
    month_form = (
        f"<form method='get' action='/expenses/report'><label>Month <select name='month'>{options}</select></label> "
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
    body = gap_panel + target_form("expenses", year, repository.get_yearly_target(tenant_id, year, "expense")) + render_report_dashboard(
        report,
        current,
        repository.list_proposals(tenant_id),
        trend,
        month_form,
        selected,
    )
    return page(
        "Monthly expense report",
        body,
        waiting_count(tenant_id, "expenses"),
        request.query_params.get("notice", ""),
        show_title=False,
        section="expenses",
    )


def selected_month(month: str | None, tenant_id: str) -> tuple[int, int, str]:
    months = month_choices(tenant_id)
    labels = [f"{year}-{mon:02d}" for year, mon in months]
    selected = month if month in labels else labels[0]
    year, mon = months[labels.index(selected)]
    return year, mon, selected


@app.get("/report.md")
@app.get("/expenses/report.md")
def report_markdown(month: str | None = None) -> Response:
    tenant = boot()
    tenant_id = str(tenant["id"])
    year, mon, selected = selected_month(month, tenant_id)
    current = repository.list_ledger(tenant_id, year, mon)
    prior_mon = mon - 1 or 12
    prior_year = year if mon > 1 else year - 1
    report = build_monthly_report(current, repository.list_ledger(tenant_id, prior_year, prior_mon), year, mon)
    gap = target_gap(
        expense_year_to_date(repository.list_ledger_year(tenant_id, year, mon)),
        repository.get_yearly_target(tenant_id, year, "expense"),
    )
    extra = ""
    if gap:
        extra = (
            f"\n## Yearly expense target\n\n"
            f"Year-to-date spend: HKD {gap['actual']}\n"
            f"Yearly target: HKD {gap['target']}\n"
            f"Difference (target minus year-to-date): HKD {gap['difference']}\n"
        )
    return Response(report["markdown"] + extra, media_type="text/markdown", headers={"Content-Disposition": f"attachment; filename=expense-report-{selected}.md"})


@app.get("/report.csv")
@app.get("/expenses/report.csv")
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


@app.get("/ledger")
def ledger_redirect() -> Response:
    return RedirectResponse("/expenses/ledger", status_code=303)


@app.get("/expenses/ledger", response_class=HTMLResponse)
def ledger_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    rows = repository.list_ledger(str(tenant["id"]))
    pending = repository.list_pending(str(tenant["id"]))
    if not rows:
        return page("Expense ledger", "<p>The expense ledger is empty until you approve cards.</p>", waiting_count(str(tenant["id"]), "expenses"), section="expenses")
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
    <form class="card" method="post" action="/expenses/ledger/correct">
      <h2>Record a correction</h2>
      <p><select name="ledger_id">{options}</select></p>
      <p><select name="category">
        <option>dining</option><option>groceries</option><option>transport</option><option>housing</option>
        <option>utilities</option><option>shopping</option><option>subscriptions</option><option>other</option>
      </select></p>
      <p><input name="reason" placeholder="Reason" required></p>
      <button type="submit">Save correction</button>
    </form>
    <form class="card" method="post" action="/expenses/ledger/delete">
      <h2>Delete an approved record</h2>
      <p>The row leaves the ledger and the monthly report. The deletion stays in the audit log. The source file stays marked as ingested until you reset.</p>
      <p><select name="ledger_id">{options}</select></p>
      <p><input name="reason" placeholder="Reason" required></p>
      <button class="danger" type="submit">Delete record</button>
    </form>
    """
    return page("Expense ledger", body, waiting_count(str(tenant["id"]), "expenses"), request.query_params.get("notice", ""), section="expenses")


@app.post("/ledger/delete")
@app.post("/expenses/ledger/delete")
def delete_ledger(ledger_id: str = Form(), reason: str = Form()) -> Response:
    tenant = boot()
    try:
        repository.delete_ledger_entry(str(tenant["id"]), ledger_id, reason, "user")
    except ValueError as exc:
        return RedirectResponse("/expenses/ledger?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/expenses/ledger?notice=" + quote("Record deleted. It no longer counts in the report."), status_code=303)


@app.post("/ledger/correct")
@app.post("/expenses/ledger/correct")
def correct_ledger(ledger_id: str = Form(), category: str = Form(), reason: str = Form()) -> Response:
    tenant = boot()
    allowed = {"dining", "groceries", "transport", "housing", "utilities", "shopping", "subscriptions", "other"}
    if category not in allowed:
        return RedirectResponse("/expenses/ledger?notice=" + quote("Choose a known category."), status_code=303)
    try:
        repository.record_correction(str(tenant["id"]), ledger_id, category, reason, "user")
    except ValueError as exc:
        return RedirectResponse("/expenses/ledger?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/expenses/ledger?notice=" + quote("Correction recorded. The original event remains in the audit log."), status_code=303)


@app.get("/audit")
def audit_redirect() -> Response:
    return RedirectResponse("/expenses/audit", status_code=303)


@app.get("/expenses/audit", response_class=HTMLResponse)
def audit_page() -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    rows = repository.list_audit(str(tenant["id"]), scope="expense")
    if not rows:
        return page("Expense audit log", "<p>No expense decisions have been recorded yet.</p>", waiting_count(str(tenant["id"]), "expenses"), section="expenses")
    table = "".join(
        f"<tr><td>{esc(row['created_at'])}</td><td>{esc(row['action'])}</td><td>{esc(row['entity_type'])}</td>"
        f"<td>{esc(row['actor'])}</td><td>{esc(row['detail'])}</td></tr>"
        for row in rows
    )
    body = f"<table><thead><tr><th>When</th><th>Action</th><th>Entity</th><th>Actor</th><th>Detail</th></tr></thead><tbody>{table}</tbody></table>"
    return page("Expense audit log", body, waiting_count(str(tenant["id"]), "expenses"), section="expenses")


def _wealth_paths(folder_name: str) -> list[str]:
    folder = SAMPLES_DIR / "wealth"
    return [str(path) for path in sorted(folder.glob(folder_name))]


def wealth_cards(pending: list[dict]) -> str:
    return "".join(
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


@app.get("/wealth", response_class=HTMLResponse)
def wealth_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    waiting = waiting_count(tenant_id, "wealth")
    body = f"""
    <p>Wealth statements are checked in Python and stored as a snapshot only after you approve them. Base currency is HKD.</p>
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
      <h2>Upload wealth statements</h2>
      <p>HSBC, Bright Smart, Binance, Futu securities, or Futu crypto PDFs, or a brokerage CSV with a row_type column. Up to 8 files and 5 MB each. {waiting} card(s) waiting for approval.</p>
      <input type="file" name="files" multiple accept=".csv,.pdf">
      <p><button type="submit">Parse wealth files</button></p>
    </form>
    {target_form("wealth", 2026, repository.get_yearly_target(tenant_id, 2026, "wealth"))}
    <form class="card" method="post" action="/wealth/reset">
      <h2>Reset wealth data</h2>
      <p>Clears brokerage files, the wealth approval queue, snapshots, holdings, and the wealth audit log. Expense data stays. The yearly wealth target stays so you can adjust it later.</p>
      <label><input type="checkbox" name="confirm" value="1" required> I want to clear wealth data</label>
      <p><button class="danger" type="submit">Reset wealth data</button></p>
    </form>
    """
    return page("Bring in wealth statements", body, waiting, request.query_params.get("notice", ""), section="wealth")


@app.get("/wealth/queue", response_class=HTMLResponse)
def wealth_queue_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    pending = repository.list_wealth_pending(tenant_id)
    body = wealth_cards(pending) or "<p>Nothing is waiting. Upload a wealth statement to create a card.</p>"
    return page("Wealth approval queue", body, waiting_count(tenant_id, "wealth"), request.query_params.get("notice", ""), section="wealth")


@app.get("/wealth/ledger", response_class=HTMLResponse)
def wealth_ledger_page(request: Request) -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    tenant_id = str(tenant["id"])
    snapshots = repository.list_snapshots(tenant_id)
    if not snapshots:
        return page("Wealth ledger", "<p>The wealth ledger is empty until you approve a snapshot.</p>", waiting_count(tenant_id, "wealth"), section="wealth")
    rows = "".join(
        "<tr>"
        f"<td>{esc(row['as_of'])}</td><td>{esc(row['account'])}</td>"
        f"<td>HK${esc(row['market_value_base'])}</td><td>HK${esc(row['cash_base'])}</td>"
        f"<td>HK${esc(row['unrealized_pnl_base'])}</td><td>{esc(row['citation'])}</td>"
        "</tr>"
        for row in snapshots
    )
    latest = snapshots[-1]
    holdings = repository.list_holdings(str(latest["id"]))
    holding_rows = "".join(
        "<tr>"
        f"<td>{esc(row['symbol'])}</td><td>{esc(row['name'])}</td><td>{esc(row['quantity'])}</td>"
        f"<td>{esc(row['price'])} {esc(row['currency'])}</td><td>HK${esc(row['market_value_base'])}</td>"
        "</tr>"
        for row in holdings
    )
    body = f"""
    <p>Approved snapshots stay on the wealth ledger. Expense rows are kept separately.</p>
    <table><thead><tr><th>As of</th><th>Account</th><th>Market value</th><th>Cash</th><th>Unrealized P&amp;L</th><th>Source</th></tr></thead>
    <tbody>{rows}</tbody></table>
    <section class="card">
      <h2>Holdings on {esc(latest['as_of'])}</h2>
      <table><thead><tr><th>Symbol</th><th>Name</th><th>Quantity</th><th>Price</th><th>Value</th></tr></thead>
      <tbody>{holding_rows}</tbody></table>
    </section>
    """
    return page("Wealth ledger", body, waiting_count(tenant_id, "wealth"), request.query_params.get("notice", ""), section="wealth")


@app.get("/wealth/audit", response_class=HTMLResponse)
def wealth_audit_page() -> HTMLResponse:
    tenant, error = boot_or_error()
    if error:
        return error
    rows = repository.list_audit(str(tenant["id"]), scope="wealth")
    if not rows:
        return page("Wealth audit log", "<p>No wealth decisions have been recorded yet.</p>", waiting_count(str(tenant["id"]), "wealth"), section="wealth")
    table = "".join(
        f"<tr><td>{esc(row['created_at'])}</td><td>{esc(row['action'])}</td><td>{esc(row['entity_type'])}</td>"
        f"<td>{esc(row['actor'])}</td><td>{esc(row['detail'])}</td></tr>"
        for row in rows
    )
    body = f"<table><thead><tr><th>When</th><th>Action</th><th>Entity</th><th>Actor</th><th>Detail</th></tr></thead><tbody>{table}</tbody></table>"
    return page("Wealth audit log", body, waiting_count(str(tenant["id"]), "wealth"), section="wealth")


@app.post("/wealth/reset")
def reset_wealth_data(confirm: str | None = Form(default=None)) -> Response:
    if confirm != "1":
        return RedirectResponse("/wealth?notice=" + quote("Confirm the reset before clearing wealth data."), status_code=303)
    tenant = boot()
    repository.reset_wealth(str(tenant["id"]), actor="user")
    return RedirectResponse("/wealth?notice=" + quote("Wealth data cleared. Expense data was left in place."), status_code=303)


@app.post("/wealth/target")
def save_wealth_target(year: str = Form(), amount: str = Form()) -> Response:
    tenant = boot()
    try:
        target_year, target_amount = parse_target(year, amount)
        repository.set_yearly_target(str(tenant["id"]), target_year, "wealth", target_amount, "user")
    except (ValueError, ArithmeticError) as exc:
        return RedirectResponse("/wealth?notice=" + quote(str(exc)), status_code=303)
    destination = "/wealth/report" if repository.list_snapshots(str(tenant["id"])) else "/wealth"
    return RedirectResponse(destination + "?notice=" + quote(f"Yearly wealth target for {target_year} saved."), status_code=303)


@app.post("/wealth/baseline")
def load_wealth_baseline() -> Response:
    tenant = boot()
    paths = _wealth_paths("2026-10-*.csv")
    if repository.list_snapshots(str(tenant["id"])):
        notice = "A wealth snapshot is already stored. Reset wealth data if you want to load the baseline again."
    else:
        result = start_wealth_review(paths, actor=DEMO_WEALTH_BASELINE, auto_approve=True)
        notice = "Posted the October wealth snapshot."
        if result["skipped"]:
            notice = "October wealth baseline was already ingested."
    return RedirectResponse("/wealth?notice=" + quote(notice), status_code=303)


@app.post("/wealth/samples/november")
def load_wealth_november() -> Response:
    boot()
    result = start_wealth_review(_wealth_paths("2026-11-*.csv"), actor="user")
    notice = f"{len(result['created'])} wealth card is waiting for approval."
    if result["skipped"]:
        notice = "The November brokerage sample was already ingested."
    return RedirectResponse("/wealth/queue?notice=" + quote(notice), status_code=303)


@app.post("/wealth/upload")
async def upload_wealth(files: list[UploadFile] = File(default=[])) -> Response:
    boot()
    if not files:
        return RedirectResponse("/wealth?notice=" + quote("Choose at least one wealth statement PDF or brokerage CSV."), status_code=303)
    if len(files) > MAX_UPLOAD_FILES:
        return RedirectResponse("/wealth?notice=" + quote(f"Upload at most {MAX_UPLOAD_FILES} files at a time."), status_code=303)
    uploads = []
    try:
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            if len(data) > MAX_UPLOAD_BYTES:
                raise ValueError("Each upload must be 5 MB or smaller")
            uploads.append((safe_upload_name(upload.filename or "wealth.pdf"), data))
        result = start_wealth_uploads(uploads, actor="user")
    except ValueError as exc:
        return RedirectResponse("/wealth?notice=" + quote(str(exc)), status_code=303)
    except Exception as exc:
        logging.exception("Wealth upload failed")
        detail = str(exc).strip() or exc.__class__.__name__
        return RedirectResponse(
            "/wealth?notice=" + quote(f"The wealth file could not be parsed. {detail}"),
            status_code=303,
        )
    notice = f"{len(result['created'])} wealth card(s) need a decision."
    if result["skipped"]:
        notice += " Some files were already ingested and were not counted again."
    return RedirectResponse("/wealth/queue?notice=" + quote(notice), status_code=303)


@app.post("/wealth/decide")
def decide_wealth_card(proposal_id: str = Form(), decision: str = Form()) -> Response:
    boot()
    try:
        decide_wealth(proposal_id, decision, actor="user")
    except ValueError as exc:
        return RedirectResponse("/wealth/queue?notice=" + quote(str(exc)), status_code=303)
    notice = "Snapshot approved." if decision == "approved" else "Wealth card rejected."
    target = "/wealth/report" if decision == "approved" else "/wealth/queue"
    return RedirectResponse(target + "?notice=" + quote(notice), status_code=303)


def _latest_account_snapshots(snapshots: list[dict]) -> list[dict]:
    latest: dict[str, dict] = {}
    for row in snapshots:
        latest[row["account"]] = row
    return sorted(latest.values(), key=lambda row: (str(row["as_of"]), row["account"]))


def _combined_snapshot(rows: list[dict]) -> dict:
    latest = max(rows, key=lambda row: row["as_of"])
    external = money("0")
    for row in rows:
        payload = row.get("payload") or {}
        external = money(external + money(payload.get("external_flow_base") or 0))
    return {
        "as_of": latest["as_of"],
        "account": ", ".join(row["account"] for row in rows),
        "market_value_base": sum((money(row["market_value_base"]) for row in rows), money("0")),
        "cost_basis_base": sum((money(row["cost_basis_base"]) for row in rows), money("0")),
        "cash_base": sum((money(row["cash_base"]) for row in rows), money("0")),
        "realized_pnl_base": sum((money(row["realized_pnl_base"]) for row in rows), money("0")),
        "unrealized_pnl_base": sum((money(row["unrealized_pnl_base"]) for row in rows), money("0")),
        "external_flow_base": str(external),
        "accounts": [
            {
                "account": row["account"],
                "as_of": row["as_of"].isoformat(),
                "market_value_base": str(row["market_value_base"]),
            }
            for row in rows
        ],
    }


def _prior_combined(snapshots: list[dict], current_rows: list[dict]) -> dict | None:
    prior_rows = []
    for current in current_rows:
        earlier = [
            row
            for row in snapshots
            if row["account"] == current["account"] and row["as_of"] < current["as_of"]
        ]
        if not earlier:
            return None
        prior_rows.append(earlier[-1])
    return _combined_snapshot(prior_rows)


def _wealth_holdings(rows: list[dict]) -> list[dict]:
    holdings = []
    for snapshot in rows:
        for holding in repository.list_holdings(str(snapshot["id"])):
            holdings.append({**holding, "account": snapshot["account"]})
    return holdings


def _wealth_report_context(tenant_id: str, target: str | None, years: str | None, contribution: str | None):
    snapshots = repository.list_snapshots(tenant_id)
    if not snapshots:
        return None
    current_rows = _latest_account_snapshots(snapshots)
    current = _combined_snapshot(current_rows)
    prior = _prior_combined(snapshots, current_rows)
    holdings = _wealth_holdings(current_rows)
    report = build_wealth_report(
        current,
        holdings,
        prior,
        repository.allocation_targets(tenant_id),
        money(target or "500000"),
        int(years or 15),
        money(contribution or "3000"),
    )
    report["accounts"] = current["accounts"]
    if len({row["as_of"] for row in current_rows}) > 1:
        report["observations"].insert(
            0,
            "Accounts are combined from each account's latest approved statement, and those statement dates are not all the same.",
        )
        report["markdown"] = report["markdown"].replace(
            "## Holdings",
            "Accounts are combined from each account's latest approved statement, and those statement dates are not all the same.\n\n## Holdings",
            1,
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
        return page("Wealth report", f"<p>{esc(str(exc))}</p>", waiting_count(tenant_id, "wealth"), section="wealth")
    if context is None:
        return page(
            "Wealth report",
            "<p>No approved snapshot yet. Upload a wealth statement on the Wealth page.</p>",
            waiting_count(tenant_id, "wealth"),
            section="wealth",
        )
    report, holdings = context
    year = int(str(report["as_of"])[:4])
    form = (
        "<form method='get' action='/wealth/report'>"
        f"<label>Scenario target <input name='target' value='{esc(report['target_value'])}'></label> "
        f"<label>Years <input name='years' value='{esc(report['years'])}'></label> "
        f"<label>Monthly addition <input name='contribution' value='{esc(report['monthly_contribution'])}'></label> "
        "<button type='submit'>Show</button></form>"
    )
    panel = wealth_gap_panel(year, money(report["market_value_base"]), repository.get_yearly_target(tenant_id, year, "wealth"))
    panel += target_form("wealth", year, repository.get_yearly_target(tenant_id, year, "wealth"))
    body = render_wealth_report(report, holdings, form, panel)
    return page("Wealth report", body, waiting_count(tenant_id, "wealth"), request.query_params.get("notice", ""), show_title=False, section="wealth")


@app.get("/wealth/report.md")
def wealth_report_markdown() -> Response:
    tenant = boot()
    context = _wealth_report_context(str(tenant["id"]), None, None, None)
    if context is None:
        return Response("No approved snapshot yet.", media_type="text/plain")
    report, _holdings = context
    year = int(str(report["as_of"])[:4])
    gap = target_gap(money(report["market_value_base"]), repository.get_yearly_target(str(tenant["id"]), year, "wealth"))
    markdown = report["markdown"]
    if gap:
        markdown += (
            f"\n## Yearly wealth target\n\n"
            f"Market value: HKD {gap['actual']}\n"
            f"Yearly target: HKD {gap['target']}\n"
            f"Difference (target minus market value): HKD {gap['difference']}\n"
        )
    repository.save_wealth_report(str(tenant["id"]), report["as_of"], report, markdown)
    return Response(markdown, media_type="text/markdown", headers={"Content-Disposition": "attachment; filename=wealth-report.md"})


@app.get("/wealth/report.csv")
def wealth_report_csv() -> Response:
    tenant = boot()
    snapshots = repository.list_snapshots(str(tenant["id"]))
    if not snapshots:
        return Response("No approved snapshot yet.", media_type="text/plain")
    rows = _wealth_holdings(_latest_account_snapshots(snapshots))
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["account", "symbol", "name", "asset_class", "quantity", "price", "cost_price", "currency", "market_value_base", "cost_basis_base"])
    for row in rows:
        writer.writerow([row.get("account", ""), row["symbol"], row["name"], row["asset_class"], row["quantity"], row["price"], row["cost_price"], row["currency"], row["market_value_base"], row["cost_basis_base"]])
    return Response(buffer.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=wealth-holdings.csv"})

