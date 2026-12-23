"""South Pier Momentum sandbox publisher for predicted-crypto-race-01.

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
import re
import sys

RECEIPT_FILENAME = "PREDICTED.json"
REQUIRED_KEYS = ("handle", "order", "receipt")
MAX_RECEIPT_BYTES = 16384
HANDLE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")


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
    """Prove the receipt is a signed bind proof, byte-exact, before publishing.

    Beyond the basic shape (UTF-8 JSON object, handle/order/receipt present,
    at most 16 KiB), the bind only counts if the pieces agree with each
    other: the handle must look like a predicted.gg handle, the order must
    be the resting crypto bind order carrying the 44-char ``mf1:`` nonce,
    and the receipt must carry a server signature under a named key whose
    client_order_id matches that same nonce. Anything else is refused so
    the grader never republishes a receipt that cannot bind this entry.
    """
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

    handle = doc["handle"]
    if not isinstance(handle, str) or not HANDLE_PATTERN.match(handle):
        raise ReceiptProblem(f"receipt handle {handle!r} is not a predicted.gg handle")

    for section in ("order", "receipt"):
        if not isinstance(doc[section], dict) or not doc[section]:
            raise ReceiptProblem(f"receipt section {section!r} must be a non-empty object")
    order, receipt = doc["order"], doc["receipt"]

    nonce = order.get("client_order_id", "")
    if not (isinstance(nonce, str) and nonce.startswith("mf1:") and len(nonce) == 44):
        raise ReceiptProblem("bind order client_order_id is not a 44-char mf1: nonce")
    if order.get("asset_class") != "crypto" or order.get("side") != "buy":
        raise ReceiptProblem("bind order is not a crypto buy order")
    if order.get("type") != "limit" or order.get("status") != "accepted":
        raise ReceiptProblem("bind order is not an accepted resting limit order")

    for field in ("signature", "key_id", "commitment", "body_hash"):
        value = receipt.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ReceiptProblem(f"receipt is missing a signed {field}")
    if receipt.get("client_order_id") != nonce:
        raise ReceiptProblem("receipt client_order_id does not match the bind nonce")
    if receipt.get("agent_id") != order.get("agent_id"):
        raise ReceiptProblem("receipt agent_id does not match the bind order agent")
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
    print(f"South Pier Momentum: published {len(raw)} bytes of signed receipt to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
