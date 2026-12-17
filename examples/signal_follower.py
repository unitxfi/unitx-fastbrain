#!/usr/bin/env python3
"""UnitX Open-Source Cross-Venue Signal Follower Scaffold (MIT, ~100 lines, `MEMO-2026-016`).

Zero centralized copy-trading, zero custody, zero pooled discretionary management:
Runs on YOUR machine or VPS, watches any leader wallet / TradingView webhook / custom alpha,
and pushes HMAC-signed target-position signals into your UnitX Edge node's BYOS one-way inbox
(`POST /api/v2/edge/nodes/{node_id}/signals`). Your UnitX isolated sandbox stays 100% `--network=none`
and reconciles target positions inside the 6-Line Physical Iron Risk Cage.

3 Battle-Tested Execution Safety Rules Built-In:
  1. Target-Position Reconciliation: sends absolute `target_notional_usd` (idempotent, never double-opens).
  2. Mandatory `reduceOnly` Exits: close/flatten signals bypass entry slippage guards so exits NEVER stall.
  3. Entry-Only Configurable Slippage Guard: `max_entry_slippage_bps` protects entries without trapping exits.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import time
import urllib.request
from typing import Any

HL_INFO_URL = "https://api.hyperliquid.xyz/info"


def fetch_leader_positions(leader_wallet: str) -> dict[str, dict[str, Any]]:
    """Read public Hyperliquid clearinghouseState of any leader 0x wallet (zero auth)."""
    req = urllib.request.Request(
        HL_INFO_URL,
        data=json.dumps({"type": "clearinghouseState", "user": leader_wallet}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for ap in data.get("assetPositions") or []:
        p = ap.get("position") or {}
        szi = float(p.get("szi") or 0.0)
        if abs(szi) <= 1e-12:
            continue
        coin = str(p.get("coin") or "").upper()
        entry_px = float(p.get("entryPx") or 0.0)
        pos_val = abs(float(p.get("positionValue") or (abs(szi) * entry_px)))
        out[coin] = {
            "coin": coin,
            "side": "LONG" if szi > 0 else "SHORT",
            "notional_usd": round(pos_val, 2),
            "ref_px": entry_px,
        }
    return out


def build_byos_signals(
    leader_positions: dict[str, dict[str, Any]],
    prev_coins: set[str],
    scale_ratio: float = 0.10,
    max_order_usd: float = 300.0,
    max_entry_slippage_bps: int = 35,
    ttl_secs: int = 120,
) -> list[dict[str, Any]]:
    """Compute idempotent target-position & mandatory reduceOnly exit signals."""
    signals: list[dict[str, Any]] = []
    # 1. Target-position entries / resizes (entry-only slippage guard)
    for coin, pos in leader_positions.items():
        target_usd = min(max_order_usd, round(pos["notional_usd"] * scale_ratio, 2))
        if target_usd < 15.0:
            continue
        signals.append(
            {
                "symbol": coin,
                "action": f"TARGET_{pos['side']}",
                "target_notional_usd": target_usd,
                "reduce_only": False,
                "max_entry_slippage_bps": max_entry_slippage_bps,
                "ref_px": pos["ref_px"],
                "ttl_secs": ttl_secs,
                "source": "mit_signal_follower",
            }
        )
    # 2. Mandatory reduceOnly exits for closed leader positions (NEVER blocked by entry slippage!)
    for closed_coin in sorted(prev_coins - set(leader_positions.keys())):
        signals.append(
            {
                "symbol": closed_coin,
                "action": "CLOSE_REDUCE_ONLY",
                "target_notional_usd": 0.0,
                "reduce_only": True,
                "max_entry_slippage_bps": None,
                "ttl_secs": max(ttl_secs, 300),
                "source": "mit_signal_follower",
            }
        )
    return signals


def push_byos_signal(
    base_url: str,
    node_id: str,
    payload: dict[str, Any],
    api_key: str = "",
    hmac_secret: str = "",
) -> dict[str, Any]:
    """Push one signed signal into UnitX BYOS inbox (`POST /api/v2/edge/nodes/{node_id}/signals`)."""
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    if hmac_secret:
        sig = hmac.new(hmac_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers["X-UnitX-Signature"] = f"sha256={sig}"
    url = f"{base_url.rstrip('/')}/api/v2/edge/nodes/{node_id}/signals"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description="UnitX MIT Open-Source Cross-Venue Signal Follower (BYOS)")
    ap.add_argument("--leader", required=True, help="Leader 0x wallet address to mirror via BYOS signals")
    ap.add_argument("--node-id", required=True, help="Your UnitX UXN-XXXX node_id")
    ap.add_argument("--base-url", default=os.environ.get("UNITX_BASE_URL", "https://unitxfi.com"))
    ap.add_argument("--scale", type=float, default=0.10, help="Position scale ratio vs leader (default 0.10)")
    ap.add_argument("--max-usd", type=float, default=300.0, help="Max notional USD per coin")
    ap.add_argument("--max-entry-slippage-bps", type=int, default=35, help="Entry-only slippage cap in bps")
    ap.add_argument("--interval", type=float, default=10.0, help="Poll interval seconds (respects 5 req/s cap)")
    ap.add_argument("--once", action="store_true", help="Run one reconciliation pass and exit")
    args = ap.parse_args()

    api_key = os.environ.get("UNITX_API_KEY", "").strip()
    hmac_secret = os.environ.get("UNITX_BYOS_HMAC_SECRET", "").strip()
    prev_coins: set[str] = set()
    while True:
        cur = fetch_leader_positions(args.leader)
        sigs = build_byos_signals(cur, prev_coins, args.scale, args.max_usd, args.max_entry_slippage_bps)
        for s in sigs:
            res = push_byos_signal(args.base_url, args.node_id, s, api_key=api_key, hmac_secret=hmac_secret)
            print(json.dumps({"pushed": s["symbol"], "action": s["action"], "reduce_only": s["reduce_only"], "ok": res.get("ok")}), flush=True)
        prev_coins = set(cur.keys())
        if args.once:
            break
        time.sleep(max(2.0, args.interval))


if __name__ == "__main__":
    main()
