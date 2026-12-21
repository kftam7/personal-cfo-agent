"""Require the signed-in viewer before any ledger page or write."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "cursor" / "check_viewer.mjs"

_lock = threading.Lock()
_process: subprocess.Popen[str] | None = None


def _checker() -> subprocess.Popen[str]:
    global _process
    if _process is None or _process.poll() is not None:
        _process = subprocess.Popen(
            ["node", str(CHECKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=str(ROOT),
        )
    return _process


def verified_viewer(headers: dict[str, str]) -> dict:
    """Return the helper's decision. Never logs headers or tokens."""
    safe_headers = {str(key).lower(): str(value) for key, value in headers.items()}
    with _lock:
        process = _checker()
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(safe_headers) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
    if not line:
        return {"verified": False, "reason": "identity_check_failed"}
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return {"verified": False, "reason": "identity_check_failed"}
    if payload.get("verified") is True and payload.get("sub"):
        return {"verified": True, "sub": payload["sub"], "kind": payload.get("kind")}
    return {"verified": False, "reason": payload.get("reason") or "unverified"}
