"""Local merchant embeddings used only as a secondary similarity signal."""

from __future__ import annotations

import hashlib
import math
from decimal import Decimal

from core.config import EMBEDDING_DIM


def embed_text(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIM
    normalized = " ".join(text.lower().split())
    grams = [normalized[i : i + 3] for i in range(max(len(normalized) - 2, 1))]
    if not grams:
        grams = [normalized or "empty"]
    for gram in grams:
        digest = hashlib.sha256(gram.encode("utf-8")).digest()
        index = int.from_bytes(digest[:2], "big") % EMBEDDING_DIM
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def cosine(left: list[float], right: list[float]) -> Decimal:
    if not left or not right or len(left) != len(right):
        return Decimal("0")
    dot = sum(a * b for a, b in zip(left, right))
    return Decimal(str(round(dot, 4)))
