"""Deterministic matching and classification. All money math uses Decimal."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from difflib import SequenceMatcher

from core.money import abs_money, cents, money

ALIASES = {
    "星巴克": "starbucks",
    "starbucks": "starbucks",
    "海底捞": "haidilao",
    "haidilao": "haidilao",
    "美团": "meituan",
    "meituan": "meituan",
    "netflix": "netflix",
    "pure fitness": "pure fitness",
    "pure": "pure fitness",
    "parknshop": "parknshop",
    "百佳": "parknshop",
    "中国移动": "china mobile",
    "apple": "apple",
    "luckin": "luckin",
    "瑞幸": "luckin",
}

TRANSFER_HINTS = ("transfer", "top up", "top-up", "充值", "转账", "轉賬", "wallet top", "提现", "withdrawal")
INSTALLMENT_RE = re.compile(r"(installment|分期)\s*(\d+)\s*/\s*(\d+)", re.I)


def normalize_merchant(raw: str) -> str:
    stripped = re.sub(r"^(财付通|支付宝|微信支付)[-—\s]*", "", raw.strip(), flags=re.I)
    text = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", " ", stripped.lower()).strip()
    text = re.sub(r"\s+", " ", text)
    for needle, canonical in ALIASES.items():
        if needle in text:
            return canonical
    return text or "unknown"


def merchant_similarity(left: str, right: str) -> Decimal:
    a = normalize_merchant(left)
    b = normalize_merchant(right)
    if a == b:
        return Decimal("1")
    ratio = SequenceMatcher(None, a, b).ratio()
    return Decimal(str(round(ratio, 4)))


def looks_like_transfer(description: str, merchant: str) -> bool:
    blob = f"{description} {merchant}".lower()
    return any(hint in blob for hint in TRANSFER_HINTS)


def installment_label(description: str) -> str | None:
    match = INSTALLMENT_RE.search(description)
    if not match:
        return None
    return f"{match.group(2)}/{match.group(3)}"


def _naive(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.replace(tzinfo=None)
    return value


def within_hours(left: datetime, right: datetime, hours: int) -> bool:
    return abs(_naive(left) - _naive(right)) <= timedelta(hours=hours)


def amounts_match(left: object, right: object, tolerance: Decimal = Decimal("0.02")) -> bool:
    return abs(cents(left) - cents(right)) <= tolerance


def classify_records(
    records: list[dict],
    history: list[dict],
    rag_scores: dict[tuple[str, str], Decimal] | None = None,
) -> list[dict]:
    """Classify a batch against itself and approved history.

    rag_scores may raise a merchant-similarity note, but amount, time, and
    string rules remain the classification authority.
    """
    rag_scores = rag_scores or {}
    classified = [dict(record) for record in records]
    for item in classified:
        item.setdefault("flags", [])
        item.setdefault("matched_key", None)
        item["classification"] = "new"
        item["classification_reason"] = "No duplicate, transfer, or installment rule matched."

    _mark_transfers(classified)
    _mark_wallet_funding(classified)
    _mark_duplicates(classified, history, rag_scores)
    _mark_stated_movements(classified)
    _mark_installments(classified)
    _mark_income(classified)
    _flag_price_hikes(classified, history)
    return classified


def _pair_key(item: dict) -> str:
    return item["source_row_key"]


def _mark_transfers(records: list[dict]) -> None:
    used: set[str] = set()
    for i, left in enumerate(records):
        if _pair_key(left) in used:
            continue
        if not looks_like_transfer(left["description"], left["merchant_raw"]) and left.get("category") != "transfer":
            # Still allow a pure opposite-amount wallet movement when one side is hinted.
            pass
        for right in records[i + 1 :]:
            if _pair_key(right) in used:
                continue
            if left["account"] == right["account"]:
                continue
            left_amt = money(left["amount_base"])
            right_amt = money(right["amount_base"])
            if left_amt == 0 or right_amt == 0:
                continue
            if (left_amt > 0) == (right_amt > 0):
                continue
            if not amounts_match(abs_money(left_amt), abs_money(right_amt), Decimal("0.05")):
                continue
            if not within_hours(left["occurred_at"], right["occurred_at"], 72):
                continue
            hinted = looks_like_transfer(left["description"], left["merchant_raw"]) or looks_like_transfer(
                right["description"], right["merchant_raw"]
            )
            if not hinted:
                continue
            reason = (
                f"Opposite amounts {abs_money(left_amt)} and {abs_money(right_amt)} HKD "
                f"across {left['account']} and {right['account']} within 72 hours."
            )
            for item, other in ((left, right), (right, left)):
                item["classification"] = "transfer"
                item["classification_reason"] = reason
                item["matched_key"] = other["source_row_key"]
                item["category"] = "transfer"
            used.add(_pair_key(left))
            used.add(_pair_key(right))
            break


def _similar_enough(left: dict, right: dict, rag_scores: dict[tuple[str, str], Decimal]) -> tuple[bool, Decimal]:
    score = merchant_similarity(left["merchant_normalized"], right["merchant_normalized"])
    rag = rag_scores.get((left["merchant_normalized"], right["merchant_normalized"]), Decimal("0"))
    # Secondary signal: a strong embedding match can support a borderline string score.
    if score >= Decimal("0.62"):
        return True, score
    if score >= Decimal("0.45") and rag >= Decimal("0.82"):
        return True, score
    return False, score


def _mark_duplicates(
    records: list[dict],
    history: list[dict],
    rag_scores: dict[tuple[str, str], Decimal],
) -> None:
    pool = records + [
        {
            **entry,
            "source_row_key": f"ledger:{entry.get('id', entry.get('idempotency_key'))}",
            "from_history": True,
        }
        for entry in history
        if entry.get("include_in_expenses", True)
    ]
    for i, left in enumerate(records):
        if left["classification"] == "transfer":
            continue
        for right in pool:
            if right.get("source_row_key") == left.get("source_row_key"):
                continue
            if right.get("classification") in {"transfer", "duplicate"}:
                continue
            # Two charges on the same account can share a merchant and amount without being the same payment.
            if (
                not right.get("from_history")
                and left.get("source_kind") == right.get("source_kind")
                and left.get("account") == right.get("account")
            ):
                continue
            if not amounts_match(abs_money(left["amount_base"]), abs_money(right["amount_base"])):
                continue
            if not within_hours(left["occurred_at"], right["occurred_at"], 36):
                continue
            similar, score = _similar_enough(left, right, rag_scores)
            if not similar:
                continue
            # Prefer keeping the statement row; mark the later or receipt row as duplicate.
            left_is_receipt = left.get("source_kind") == "receipt"
            right_is_receipt = right.get("source_kind") == "receipt"
            if left_is_receipt or (not right_is_receipt and left["occurred_at"] >= right["occurred_at"] and left["source_row_key"] > right.get("source_row_key", "")):
                target = left
                other = right
            elif right.get("from_history"):
                target = left
                other = right
            else:
                continue
            target["classification"] = "duplicate"
            target["matched_key"] = other["source_row_key"]
            target["classification_reason"] = (
                f"Same amount {abs_money(left['amount_base'])} HKD, merchant similarity {score}, "
                f"within 36 hours of {other.get('citation', other['source_row_key'])}."
            )
            target["flags"] = list(target.get("flags") or []) + [
                {"kind": "duplicate", "matched": other["source_row_key"], "similarity": str(score)}
            ]
            break


def _wallet_channel(item: dict) -> str:
    blob = f"{item.get('merchant_raw', '')} {item.get('description', '')} {item.get('payment_method', '')}"
    if item.get("source_kind") == "wechat" or "财付通" in blob or "微信" in blob:
        return "wechat"
    if item.get("source_kind") == "alipay" or "支付宝" in blob:
        return "alipay"
    return ""


def _mark_wallet_funding(records: list[dict]) -> None:
    """A bank card charge that funded a wallet payment is the same spend as the wallet row."""
    wallets = [item for item in records if item.get("source_kind") in {"wechat", "alipay"}]
    for bank in records:
        if bank.get("source_kind") not in {"boc", "hangseng"}:
            continue
        if bank.get("classification") == "transfer":
            continue
        channel = _wallet_channel(bank)
        if channel not in {"wechat", "alipay"}:
            continue
        for wallet in wallets:
            if wallet.get("classification") == "transfer":
                continue
            if _wallet_channel(wallet) != channel:
                continue
            if wallet.get("currency") != bank.get("currency"):
                continue
            if not amounts_match(abs_money(wallet["amount"]), abs_money(bank["amount"])):
                continue
            if (money(wallet["amount"]) > 0) != (money(bank["amount"]) > 0):
                continue
            if not within_hours(wallet["occurred_at"], bank["occurred_at"], 36):
                continue
            bank["classification"] = "duplicate"
            bank["matched_key"] = wallet["source_row_key"]
            bank["classification_reason"] = (
                f"Bank row funded a {channel} payment of {abs_money(bank['amount'])} {bank['currency']} "
                f"already listed in {wallet.get('citation', wallet['source_row_key'])}."
            )
            bank["flags"] = list(bank.get("flags") or []) + [
                {"kind": "duplicate", "matched": wallet["source_row_key"], "reason": "wallet-funding"}
            ]
            break


def _own_account_movement(item: dict) -> bool:
    blob = f"{item.get('description', '')} {item.get('merchant_raw', '')}".lower()
    hints = ("提现", "e-banking pymt", "payment - thank you", "cr to", "wo transfer", "wise payments", "top up", "top-up")
    return any(hint in blob for hint in hints)


def _mark_stated_movements(records: list[dict]) -> None:
    for item in records:
        if item["classification"] != "new":
            continue
        if item.get("category") == "transfer" and _own_account_movement(item):
            item["classification"] = "transfer"
            item["classification_reason"] = "Statement labels this row as an own-account movement."
        elif item.get("category") == "income" and money(item["amount"]) > 0:
            item["classification"] = "income"
            item["classification_reason"] = "Credit categorized as income; excluded from expense totals."


def _mark_installments(records: list[dict]) -> None:
    for item in records:
        if item["classification"] in {"transfer", "duplicate"}:
            continue
        label = installment_label(item["description"])
        if label:
            item["classification"] = "installment"
            item["classification_reason"] = f"Installment marker {label} found in the source description."
            item["flags"] = list(item.get("flags") or []) + [{"kind": "installment", "label": label}]


def _mark_income(records: list[dict]) -> None:
    for item in records:
        if item["classification"] != "new":
            continue
        if money(item["amount"]) > 0 and item.get("category") == "income":
            item["classification"] = "income"
            item["classification_reason"] = "Credit categorized as income; excluded from expense totals."


def _flag_price_hikes(records: list[dict], history: list[dict]) -> None:
    previous: dict[str, list[Decimal]] = {}
    for entry in history:
        if not entry.get("include_in_expenses", True):
            continue
        previous.setdefault(entry["merchant_normalized"], []).append(abs_money(entry["amount_base"]))
    for item in records:
        if item["classification"] in {"transfer", "duplicate", "income"}:
            continue
        amounts = previous.get(item["merchant_normalized"])
        if not amounts:
            continue
        stable = len(set(amounts)) == 1
        if item.get("category") != "subscriptions" and not stable:
            continue
        baseline = sorted(amounts)[len(amounts) // 2]
        current = abs_money(item["amount_base"])
        if baseline <= 0:
            continue
        increase = current - baseline
        if current >= baseline * Decimal("1.08") and increase >= Decimal("5"):
            pct = ((current - baseline) / baseline * Decimal("100")).quantize(Decimal("0.1"))
            item["flags"] = list(item.get("flags") or []) + [
                {
                    "kind": "price_hike",
                    "previous": str(baseline),
                    "current": str(current),
                    "increase_pct": str(pct),
                }
            ]


def spending_spikes(current: dict[str, Decimal], prior: dict[str, Decimal]) -> list[dict]:
    spikes = []
    for category, amount in current.items():
        baseline = prior.get(category, Decimal("0"))
        if baseline <= 0:
            continue
        if amount >= baseline * Decimal("1.5") and (amount - baseline) >= Decimal("100"):
            spikes.append(
                {
                    "kind": "spike",
                    "category": category,
                    "current": str(cents(amount)),
                    "previous": str(cents(baseline)),
                }
            )
    return spikes
