from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from core.config import llm_api_key, llm_base_url, llm_model
from core.money import money
from phase1.parsers import parse_file


class ExtractedTransaction(BaseModel):
    occurred_at: str
    merchant: str
    description: str
    amount: str
    currency: str
    citation: str
    confidence: float = Field(ge=0, le=1)


def extract_path(path: Path, allow_llm: bool = False) -> list[dict]:
    rows = parse_file(path)
    if rows and not any(row.get("needs_llm") for row in rows):
        return rows
    if allow_llm and llm_api_key():
        extracted = extract_with_llm(path)
        if extracted:
            return extracted
    return rows


def extract_with_llm(path: Path) -> list[dict]:
    from openai import OpenAI

    client = OpenAI(api_key=llm_api_key(), base_url=llm_base_url())
    prompt = (
        "Extract every transaction from this statement or receipt. "
        "Return JSON only: {\"transactions\": [{\"occurred_at\", \"merchant\", \"description\", "
        "\"amount\", \"currency\", \"citation\", \"confidence\"}]}. "
        "Amounts must be signed: expenses negative. Cite the page or line. "
        "Do not invent rows.\n\n"
        f"FILE: {path.name}\n"
    )
    if path.suffix.lower() == ".pdf":
        from phase1.parsers import extract_pdf_text

        prompt += extract_pdf_text(path.read_bytes())
    else:
        prompt += path.read_text(encoding="utf-8", errors="replace")

    response = client.chat.completions.create(
        model=llm_model(),
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": "You extract financial rows. You never calculate totals."},
            {"role": "user", "content": prompt},
        ],
    )
    payload = json.loads(response.choices[0].message.content or "{}")
    rows = []
    for index, item in enumerate(payload.get("transactions", []), start=1):
        parsed = ExtractedTransaction.model_validate(item)
        from dateutil import parser as dateparser
        from core.rules import normalize_merchant
        from phase1.categories import categorize

        amount = money(parsed.amount)
        rows.append(
            {
                "source_kind": "llm",
                "account": "Imported",
                "occurred_at": dateparser.parse(parsed.occurred_at),
                "merchant_raw": parsed.merchant,
                "merchant_normalized": normalize_merchant(parsed.merchant),
                "description": parsed.description,
                "amount": amount,
                "currency": parsed.currency.upper(),
                "direction": "credit" if amount > 0 else "debit",
                "category": categorize(parsed.merchant, parsed.description),
                "citation": parsed.citation,
                "confidence": money(parsed.confidence),
                "extractor": f"llm:{llm_model()}",
                "source_row_key": f"{path.name}:llm-{index}",
            }
        )
    return rows
