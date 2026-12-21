from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLES_DIR = ROOT / "samples"
UPLOAD_DIR = ROOT / "uploads"
EXPORT_DIR = ROOT / "exports"

DEFAULT_DATABASE_URL = "postgresql://financial:financial@127.0.0.1:5432/financial"
DEFAULT_TENANT_SLUG = "personal"
BASE_CURRENCY = "HKD"
EMBEDDING_DIM = 384

# Explicit auto-approve rule used only to load the October sample baseline
# so November price-hike and trend checks have history. Ledger posts from
# uploaded statements still require a human decision.
DEMO_BASELINE_RULE = "demo_baseline_history"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL).strip() or DEFAULT_DATABASE_URL


def llm_api_key() -> str:
    for name in ("LLM_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def llm_base_url() -> str:
    return os.environ.get("LLM_BASE_URL", "https://api.x.ai/v1").strip()


def llm_model() -> str:
    return os.environ.get("LLM_MODEL", "grok-3").strip()
