from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import DEMO_BASELINE_RULE, SAMPLES_DIR, llm_api_key
from core.graph import resume_expense_run, start_expense_run
from core.money import cents
from core.pipeline import suggested_decision
from core.uploads import save_upload
from db import repository
from expenses.report import build_monthly_report

st.set_page_config(page_title="Ledger Desk", page_icon="📒", layout="wide")

st.markdown(
    """
    <style>
      .block-container { padding-top: 1.4rem; max-width: 1180px; }
      h1, h2, h3 { letter-spacing: -0.02em; }
      .note { color: #3d4a45; font-size: 0.95rem; }
      div[data-testid="stMetric"] { background: #fffdf8; border: 1px solid #e4ddd0; padding: 0.6rem 0.8rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


def boot() -> dict:
    repository.ensure_dirs()
    repository.init_db()
    return repository.get_tenant()


def month_options(tenant_id: str) -> list[tuple[int, int]]:
    rows = repository.list_ledger(tenant_id)
    months = sorted({(row["occurred_at"].year, row["occurred_at"].month) for row in rows}, reverse=True)
    return months or [(2026, 11)]


def load_sample_baseline(tenant_id: str) -> str:
    october = sorted((SAMPLES_DIR / "2026-10").glob("*.csv"))
    if repository.list_ledger(tenant_id, 2026, 10):
        return "October baseline is already on the ledger."
    result = start_expense_run([str(path) for path in october], actor=DEMO_BASELINE_RULE)
    decisions = {str(row["id"]): "approved" for row in result["pending"]}
    resume_expense_run(result["run_id"], decisions, actor=DEMO_BASELINE_RULE)
    return f"Posted {len(decisions)} October baseline rows under the explicit {DEMO_BASELINE_RULE} rule."


def main() -> None:
    try:
        tenant = boot()
    except RuntimeError as exc:
        st.error(str(exc))
        return
    tenant_id = str(tenant["id"])
    st.title("Ledger Desk")
    st.caption("Expense reconciliation. Statements are parsed, checked by rules, and written to the ledger only after you approve them.")

    if llm_api_key():
        st.info(
            "A model key is configured. Known statement layouts still parse locally. "
            "If you allow it on the Ingest page, text from a file the local parser cannot read is sent to that model provider for extraction. "
            "Amounts are still calculated in Python."
        )
    else:
        st.info("No LLM API key is set. Sample CSVs and text PDFs are parsed locally. Statement text stays in this app.")

    page = st.sidebar.radio(
        "Workspace",
        ["Ingest", "Approval queue", "Monthly report", "Ledger", "Audit log"],
    )
    st.sidebar.markdown("Base currency **HKD**. FX uses the stored sample HKMA rates with their source dates.")
    pending = repository.list_pending(tenant_id)
    st.sidebar.metric("Waiting for you", len(pending))

    if page == "Ingest":
        render_ingest(tenant_id)
    elif page == "Approval queue":
        render_queue(tenant_id, pending)
    elif page == "Monthly report":
        render_report(tenant_id)
    elif page == "Ledger":
        render_ledger(tenant_id)
    else:
        render_audit(tenant_id)


def render_ingest(tenant_id: str) -> None:
    st.subheader("Bring in statements")
    st.write("Upload Alipay, WeChat Pay, Bank of China, Hang Seng, credit-card, mortgage, or receipt files. Re-uploading the same bytes is ignored.")
    left, right = st.columns(2)
    with left:
        if st.button("Load October baseline", use_container_width=True):
            st.success(load_sample_baseline(tenant_id))
        if st.button("Load November sample statements", use_container_width=True):
            paths = [str(path) for path in sorted((SAMPLES_DIR / "2026-11").iterdir()) if path.is_file()]
            result = start_expense_run(paths, actor="user")
            st.session_state["run_id"] = result["run_id"]
            if result["skipped_files"]:
                st.warning("Some files were already ingested and were not counted again.")
            st.success(f"{len(result['pending'])} cards are waiting in the approval queue.")
    with right:
        uploads = st.file_uploader(
            "Or upload your own CSV, Excel, PDF, or receipt image (5 MB each)",
            type=["csv", "xlsx", "pdf", "png", "jpg", "jpeg"],
            accept_multiple_files=True,
        )
        allow_llm = False
        if llm_api_key():
            allow_llm = st.checkbox(
                "Send text from files the local parser cannot read to the configured model provider",
                value=False,
            )
        if st.button("Parse uploaded files", use_container_width=True, disabled=not uploads):
            saved = []
            try:
                for upload in uploads:
                    saved.append(str(save_upload(upload.name, bytes(upload.getbuffer()))))
                result = start_expense_run(saved, actor="user", allow_llm=allow_llm)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["run_id"] = result["run_id"]
                st.success(f"Parsed {len(saved)} file(s). {len(result['pending'])} cards need a decision.")

    st.markdown("#### What the sample month contains")
    st.write(
        "November includes a Hang Seng to WeChat wallet transfer, a Haidilao card charge that also appears on a receipt, "
        "Netflix and gym price increases against October, an Apple installment, and CNY spending converted with the stored FX rate."
    )


def render_queue(tenant_id: str, pending: list[dict]) -> None:
    st.subheader("Approval queue")
    if not pending:
        st.write("Nothing is waiting. Ingest a statement to create cards.")
        return
    st.write("Approve a card to post it. Duplicates are recommended for rejection so the same spend is not counted twice.")
    decisions: dict[str, str] = {}
    for row in pending:
        flags = row["flags"] or []
        with st.container(border=True):
            cols = st.columns([3, 2, 2])
            cols[0].markdown(f"**{row['merchant_raw']}**")
            cols[0].caption(f"{row['account']} · {row['occurred_at']:%Y-%m-%d %H:%M} · {row['citation']}")
            cols[1].markdown(f"{row['amount']} {row['currency']}")
            cols[1].caption(f"HKD {row['amount_base']} at {row['fx_rate']} ({row['fx_source']}, {row['fx_source_date']})")
            cols[2].markdown(f"`{row['classification']}`")
            cols[2].caption(f"Confidence {row['confidence']} · {row['extractor']}")
            st.write(row["classification_reason"])
            if flags:
                st.caption("Flags: " + ", ".join(flag.get("kind", "flag") for flag in flags))
            if row.get("rag_note"):
                st.caption("Historical note: " + row["rag_note"])
            choice = st.radio(
                "Decision",
                ["approved", "rejected"],
                index=0 if suggested_decision(row) == "approved" else 1,
                horizontal=True,
                key=f"decision-{row['id']}",
                label_visibility="collapsed",
            )
            decisions[str(row["id"])] = choice
    if st.button("Submit decisions", type="primary"):
        run_id = st.session_state.get("run_id") or str(pending[0]["run_id"])
        result = resume_expense_run(run_id, decisions, actor="user")
        st.success("Decisions recorded. Approved rows are on the ledger.")
        if result.get("report"):
            st.session_state["latest_report"] = result["report"]


def render_report(tenant_id: str) -> None:
    st.subheader("Monthly expense report")
    months = month_options(tenant_id)
    labels = [f"{year}-{month:02d}" for year, month in months]
    selected = st.selectbox("Month", labels)
    year, month = months[labels.index(selected)]
    current = repository.list_ledger(tenant_id, year, month)
    if not current:
        st.write("No approved ledger rows for this month yet.")
        return
    prior_month = month - 1 or 12
    prior_year = year if month > 1 else year - 1
    prior = repository.list_ledger(tenant_id, prior_year, prior_month)
    report = build_monthly_report(current, prior, year, month)
    m1, m2, m3 = st.columns(3)
    m1.metric("Expenses", f"HKD {report['expense_total']}")
    m2.metric("Prior month", f"HKD {report['prior_expense_total']}")
    m3.metric("Included rows", report["expense_count"])
    chart = pd.DataFrame(
        {"category": list(report["categories"].keys()), "HKD": [float(value) for value in report["categories"].values()]}
    )
    if not chart.empty:
        st.bar_chart(chart.set_index("category"))
    st.markdown("#### Observations")
    for note in report["observations"]:
        st.write(f"- {note}")
    st.caption(report["disclaimer"])
    anomalies = [row for row in repository.list_anomalies(tenant_id)]
    if anomalies:
        st.markdown("#### Recorded flags")
        st.dataframe(
            pd.DataFrame(
                [{"kind": row["kind"], "detail": row["detail"], "status": row["status"]} for row in anomalies]
            ),
            use_container_width=True,
            hide_index=True,
        )
    st.download_button("Download Markdown packet", report["markdown"], file_name=f"expense-report-{selected}.md")
    ledger_csv = pd.DataFrame(current).to_csv(index=False)
    st.download_button("Download ledger CSV", ledger_csv, file_name=f"ledger-{selected}.csv")


def render_ledger(tenant_id: str) -> None:
    st.subheader("Approved ledger")
    rows = repository.list_ledger(tenant_id)
    if not rows:
        st.write("The ledger is empty until you approve cards.")
        return
    frame = pd.DataFrame(rows)
    show = frame[
        [
            "occurred_at",
            "merchant_normalized",
            "amount",
            "currency",
            "amount_base",
            "category",
            "classification",
            "include_in_expenses",
            "citation",
            "version",
        ]
    ]
    st.dataframe(show, use_container_width=True, hide_index=True)
    st.markdown("#### Record a correction")
    labels = {f"{row['occurred_at']:%Y-%m-%d} {row['merchant_normalized']} ({row['category']})": str(row["id"]) for row in rows}
    chosen = st.selectbox("Ledger row", list(labels))
    category = st.selectbox("Corrected category", ["dining", "groceries", "transport", "housing", "utilities", "shopping", "subscriptions", "other"])
    reason = st.text_input("Reason")
    if st.button("Save correction"):
        try:
            repository.record_correction(tenant_id, labels[chosen], category, reason, "user")
            st.success("Correction recorded. The original event remains in the audit log.")
        except ValueError as exc:
            st.error(str(exc))


def render_audit(tenant_id: str) -> None:
    st.subheader("Audit log")
    rows = repository.list_audit(tenant_id)
    if not rows:
        st.write("No decisions have been recorded yet.")
        return
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "when": row["created_at"],
                    "action": row["action"],
                    "entity": row["entity_type"],
                    "actor": row["actor"],
                    "detail": row["detail"],
                }
                for row in rows
            ]
        ),
        use_container_width=True,
        hide_index=True,
    )


if __name__ == "__main__":
    main()
