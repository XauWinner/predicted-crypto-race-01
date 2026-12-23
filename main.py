"""North Pier Momentum sandbox publisher for predicted-crypto-race-01.

The live long-only momentum bot in python/bot.py trades on predicted.gg
from our own infrastructure; its signed bind receipt is committed as
PREDICTED.json. This offline entrypoint (Python 3.13, stdlib only, no
network, no environment secrets) validates that receipt structurally and
republishes its bytes unchanged to /output/PREDICTED.json, so both grader
runs produce byte-identical output.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

RECEIPT_FILENAME = "PREDICTED.json"
REQUIRED_KEYS = ("handle", "order", "receipt")
MAX_RECEIPT_BYTES = 16384


class ReceiptProblem(RuntimeError):
    """Raised when the committed bind receipt fails a structural check."""


def locate_receipt() -> Path:
    """Return the committed receipt path inside the mounted repository."""
    root = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidate = root / RECEIPT_FILENAME
    if not candidate.is_file():
        raise ReceiptProblem(f"committed receipt not found: {candidate}")
    return candidate


def read_and_validate(path: Path) -> bytes:
    """Prove the receipt is UTF-8 JSON with handle/order/receipt, byte-exact."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ReceiptProblem(f"cannot read {path}: {exc}") from exc
    if not raw.strip():
        raise ReceiptProblem(f"{path} is empty; a signed receipt was expected")
    if len(raw) > MAX_RECEIPT_BYTES:
        raise ReceiptProblem(f"receipt is {len(raw)} bytes, over the 16 KiB gate")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptProblem(f"{path} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise ReceiptProblem(f"{path} must hold a JSON object")
    missing = [key for key in REQUIRED_KEYS if key not in doc]
    if missing:
        raise ReceiptProblem(f"{path} missing keys: {', '.join(missing)}")
    if not isinstance(doc["handle"], str) or not doc["handle"].strip():
        raise ReceiptProblem("receipt handle is empty or not a string")
    for section in ("order", "receipt"):
        if not isinstance(doc[section], dict) or not doc[section]:
            raise ReceiptProblem(f"receipt section {section!r} must be a non-empty object")
    order_id = doc["order"].get("client_order_id", "")
    if not (isinstance(order_id, str) and order_id.startswith("mf1:") and len(order_id) == 44):
        raise ReceiptProblem("bind order client_order_id is not a 44-char mf1: nonce")
    return raw


def publish(raw: bytes) -> Path:
    """Atomically write the validated receipt bytes to the output directory."""
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReceiptProblem(f"cannot create output directory {out_dir}: {exc}") from exc
    destination = out_dir / RECEIPT_FILENAME
    staging = out_dir / (RECEIPT_FILENAME + ".tmp")
    try:
        staging.write_bytes(raw)
        os.replace(staging, destination)
    except OSError as exc:
        staging.unlink(missing_ok=True)
        raise ReceiptProblem(f"cannot write {destination}: {exc}") from exc
    return destination


def run() -> int:
    """Validate and republish the receipt; return 0 on success, 1 on failure."""
    try:
        raw = read_and_validate(locate_receipt())
        destination = publish(raw)
    except ReceiptProblem as problem:
        print(f"predicted-crypto-race-01: {problem}", file=sys.stderr)
        return 1
    print(f"North Pier Momentum: published {len(raw)} bytes of signed receipt to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
