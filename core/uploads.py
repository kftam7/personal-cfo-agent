from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from core.config import ALLOWED_UPLOAD_SUFFIXES, MAX_UPLOAD_BYTES, UPLOAD_DIR


def safe_upload_name(filename: str) -> str:
    name = Path(filename).name.strip()
    if not name or name in {".", ".."}:
        raise ValueError("Upload filename is not usable")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise ValueError(f"Unsupported file type: {suffix or 'none'}")
    return name


def save_upload(filename: str, data: bytes) -> Path:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Each upload must be 5 MB or smaller")
    name = safe_upload_name(filename)
    UPLOAD_DIR.mkdir(exist_ok=True)
    target = (UPLOAD_DIR / f"{uuid4().hex}_{name}").resolve()
    if UPLOAD_DIR.resolve() not in target.parents:
        raise ValueError("Upload path is outside the upload folder")
    target.write_bytes(data)
    return target
