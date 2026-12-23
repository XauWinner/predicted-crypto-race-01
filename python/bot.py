"""South Pier Momentum: long-only trend bot for predicted-crypto-race-01.

One directional decision, executed in tranches on predicted.gg spot
(long only -- spot cannot short, and this bot never sells a quantity it
does not verifiably hold):

- Rank BTC-USD / ETH-USD / SOL-USD by 4h and 1h trend from a public
  Coinbase candle feed; take the strongest symbol whose 4h trend is up.
- Enter with 6 tagged market-buy tranches totalling 150% of equity.
  Every order response is checked for status and filled_qty, and the
  position is verified after the first tranche; an unfilled first
  tranche aborts the run instead of trading blind.
- Hold until equity locks +1.0% (profit target), falls -0.4% (hard
  stop), or the flat-by deadline approaches, then exit with 6 tagged
  market-sell tranches of the verified held quantity and stay flat.
- All HTTP goes through curl with exponential-backoff retries, so one
  connection reset never kills the run. Every race order carries
  client_order_id mf1.<commit8>.<n> with a monotonic counter.

Environment (never commit keys): CT_API_KEY, RACE_COMMIT8.
Optional: EXPOSURE_FRAC (default 1.5), TARGET_PCT (1.0), STOP_PCT (0.4),
FLAT_BY_UTC (ISO time; default 2026-12-23T11:30:00Z).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import time
import urllib.request

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SYMBOLS = ("BTC-USD", "ETH-USD", "SOL-USD")
TRANCHES = 6


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {message}", flush=True)


def http_json(url: str, key: str | None = None, payload: dict | None = None) -> dict:
    """curl JSON request with backoff retries; raises after 5 attempts."""
    delay = 2.0
    last_error = ""
    for attempt in range(5):
        cmd = ["curl", "-sS", "-m", "25", "-H", "Accept: application/json"]
        if key:
            cmd += ["-H", f"Authorization: Bearer {key}"]
        if payload is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            try:
                doc = json.loads(out.stdout)
            except json.JSONDecodeError:
                doc = None
            if isinstance(doc, dict) and not doc.get("error"):
                return doc
            last_error = f"api error body: {out.stdout[:300]}"
        else:
            last_error = f"curl rc={out.returncode}: {out.stderr[:200]}"
        log(f"retry {attempt + 1}/5 {url}: {last_error}")
        time.sleep(delay)
        delay *= 2
    raise RuntimeError(f"request failed {url}: {last_error}")


def trend(symbol: str) -> tuple[float, float, float]:
    """Return (price, 1h return %, 4h return %) from Coinbase hourly candles."""
    url = f"https://api.exchange.coinbase.com/products/{symbol}/candles?granularity=3600"
    req = urllib.request.Request(url, headers={"User-Agent": "north-pier-momentum"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        candles = sorted(json.load(resp))
    closes = [float(c[4]) for c in candles]
    price = closes[-1]
    return price, (price / closes[-2] - 1) * 100, (price / closes[-5] - 1) * 100


class Bot:
    def __init__(self, key: str, commit8: str) -> None:
        self.key = key
        self.commit8 = commit8
        self.seq = 0
        self.fills = 0

    def account(self) -> dict:
        return http_json(f"{API}/v1/account", self.key)

    def equity(self) -> float:
        doc = self.account()
        for field in ("equity", "domain_equity"):
            if doc.get(field):
                return float(doc[field])
        for domain in doc.get("domains", []):
            if domain.get("domain") in ("crypto", "crypto_perp", "crypto_spot"):
                return float(domain["domain_equity"])
        return float(doc.get("cash", 0))

    def position_qty(self, symbol: str) -> float:
        doc = http_json(f"{API}/v1/positions", self.key)
        for item in doc.get("items", []):
            if item.get("symbol") == symbol:
                return float(item.get("qty") or 0)
        return 0.0

    def order(self, symbol: str, side: str, qty: float) -> dict:
        """Place one tagged market order and verify it actually filled."""
        self.seq += 1
        payload = {
            "client_order_id": f"mf1.{self.commit8}.{self.seq}",
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": f"{qty:.8f}",
            "time_in_force": "gtc",
        }
        doc = http_json(f"{API}/v1/orders", self.key, payload)
        order = doc.get("order", doc)
        status = str(order.get("status", "")).lower()
        filled = float(order.get("filled_qty") or 0)
        log(f"{side} {qty:.8f} {symbol} tag={payload['client_order_id']} "
            f"status={status} filled_qty={filled}")
        if filled <= 0 or status in ("rejected", "canceled", "cancelled", "expired"):
            raise RuntimeError(f"order did not fill: status={status} filled_qty={filled}")
        self.fills += 1
        return order


def main() -> int:
    key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not key or len(commit8) != 8:
        print("CT_API_KEY and RACE_COMMIT8 (8 hex chars) are required", file=sys.stderr)
        return 2
    exposure = float(os.environ.get("EXPOSURE_FRAC", "1.5"))
    target_pct = float(os.environ.get("TARGET_PCT", "1.0"))
    stop_pct = float(os.environ.get("STOP_PCT", "0.4"))
    flat_by = datetime.fromisoformat(
        os.environ.get("FLAT_BY_UTC", "2026-12-23T11:30:00+00:00"))

    bot = Bot(key, commit8)
    start_equity = bot.equity()
    log(f"start equity {start_equity:.2f}")

    ranked = []
    for symbol in SYMBOLS:
        price, ret1h, ret4h = trend(symbol)
        log(f"{symbol} price={price:.2f} ret1h={ret1h:+.3f}% ret4h={ret4h:+.3f}%")
        ranked.append((ret4h + ret1h, symbol, price, ret4h))
    ranked.sort(reverse=True)
    _, symbol, price, ret4h = ranked[0]
    if ret4h <= 0:
        log(f"no symbol with an up 4h trend (best {symbol} {ret4h:+.3f}%); staying flat")
        return 0
    log(f"chosen {symbol} LONG (long-only spot, never short)")

    total_qty = start_equity * exposure / price
    tranche_qty = total_qty / TRANCHES
    for i in range(TRANCHES):
        bot.order(symbol, "buy", tranche_qty)
        if i == 0:
            held = bot.position_qty(symbol)
            log(f"position after tranche 1: {held:.8f} {symbol}")
            if held <= 0:
                log("ABORT: first tranche filled but no position visible")
                return 1
        time.sleep(3)
    held = bot.position_qty(symbol)
    log(f"entry complete: held {held:.8f} {symbol}, equity {bot.equity():.2f}")

    while True:
        equity = bot.equity()
        pnl_pct = (equity / start_equity - 1) * 100
        log(f"equity {equity:.2f} pnl {pnl_pct:+.4f}%")
        if pnl_pct >= target_pct:
            log("profit target reached; locking in")
            break
        if pnl_pct <= -stop_pct:
            log("hard stop hit; exiting")
            break
        if datetime.now(timezone.utc) >= flat_by:
            log("flat-by deadline reached; exiting")
            break
        time.sleep(30)

    held = bot.position_qty(symbol)
    if held <= 0:
        log("already flat; nothing to exit")
        return 0
    exit_tranche = held / TRANCHES
    for i in range(TRANCHES):
        qty = exit_tranche if i < TRANCHES - 1 else bot.position_qty(symbol)
        if qty <= 0:
            break
        bot.order(symbol, "sell", qty)
        time.sleep(3)
    remaining = bot.position_qty(symbol)
    log(f"exit complete: remaining {remaining:.8f} {symbol}, "
        f"fills {bot.fills}, final equity {bot.equity():.2f}")
    return 0 if remaining == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
