"""Strategy 18: Smart-Money / Whale Flow Anti-Trap Follower.

Follows net whale / smart-money inflow signals from `ctx.custom_signals["whale_flow"]`
(or infers institutional accumulation via OI + price + non-crowded funding divergence when
standalone), explicitly filtering out stop-hunt traps using Sensum conflict entropy.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

WHALE_COINS = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "min_whale_netflow_usd",
        "label_zh": "巨鲸净流入触发线 ($)",
        "label_en": "Min Whale Netflow ($)",
        "type": "float",
        "min": 250_000.0,
        "max": 10_000_000.0,
        "step": 250_000.0,
        "default": 1_000_000.0,
        "unit": "USD",
        "desc_zh": "聪明钱单窗口净流入/流出超过此规模才判定为真主力动向",
        "desc_en": "Minimum smart-money netflow size required to validate institutional flow",
    },
    {
        "key": "anti_trap_entropy_cap",
        "label_zh": "防诱多冲突熵上限",
        "label_en": "Anti-Trap Entropy Ceiling",
        "type": "float",
        "min": 0.25,
        "max": 0.75,
        "step": 0.05,
        "default": 0.50,
        "unit": "H",
        "desc_zh": "过滤拉高出货与假消息诱多陷阱，熵值过高坚决不跟",
        "desc_en": "Reject whale-follow entries when Sensum entropy flags potential stop-hunt traps",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "跟鲸硬止损 (%)",
        "label_en": "Whale-Follow Hard Stop (%)",
        "type": "float",
        "min": 0.8,
        "max": 3.0,
        "step": 0.2,
        "default": 1.6,
        "unit": "%",
        "desc_zh": "巨鲸反手砸盘时的交易所底层硬止损保护",
        "desc_en": "Native L1 stop protecting against sudden whale reversals",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "跟踪单窗口超 100 万美元的链上巨鲸/聪明钱净流向，叠加 Sensum 防诱多过滤后顺向跟进。",
        "stop_loss": "若资金费率已极度拥挤或冲突熵超 0.5 坚决拒单，入场即锁 1.6% 原生硬止损。",
        "profit_lock": "跟对波段盈利达 +0.85% 自动把止损推进保本位，防巨鲸反手收割。",
    },
    "en": {
        "entry": "Follows verified $1M+ smart-money netflow filtered by Sensum anti-trap entropy and funding gates.",
        "stop_loss": "Skips crowded trap setups and attaches an atomic 1.6% native L1 stop on every entry.",
        "profit_lock": "Locks gains at +0.85% via breakeven ratchet so whale reversals never erase profit.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 80.0:
        return intents

    min_flow = _param(ctx, "min_whale_netflow_usd", 1_000_000.0, 250_000.0, 10_000_000.0)
    entropy_cap = _param(ctx, "anti_trap_entropy_cap", 0.50, 0.25, 0.75)
    hard_stop = _param(ctx, "hard_stop_pct", 1.6, 0.8, 3.0)
    whale_map = ctx.custom_signals.get("whale_flow", {}) if isinstance(ctx.custom_signals, dict) else {}

    for coin in WHALE_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.85:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="whale_follow_lock"))
            elif intel.is_red and pos.unrealized_pnl_pct < -0.7:
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason="whale_red_abort"))
            continue

        if intel.is_red or (math.isfinite(intel.conflict_entropy) and intel.conflict_entropy > entropy_cap):
            continue
        if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK") or len(ctx.positions) >= 2:
            continue

        raw_flow = whale_map.get(coin) if isinstance(whale_map, dict) else None
        netflow = float(raw_flow) if (isinstance(raw_flow, (int, float)) and math.isfinite(raw_flow)) else 0.0

        # Standalone fallback proxy: strong 15m absorption on negative funding (smart money buying retail panic)
        if netflow == 0.0 and math.isfinite(perp.change_15m_pct) and math.isfinite(perp.funding_ann_pct):
            if perp.change_15m_pct >= 0.85 and perp.funding_ann_pct <= -5.0 and perp.open_interest_usd >= 20_000_000.0:
                netflow = min_flow * 1.1

        if abs(netflow) < min_flow:
            continue

        side = "LONG" if netflow > 0 else "SHORT"
        # Anti-trap crowding filter: do not chase longs if funding > 35% or shorts if funding < -35%
        if side == "LONG" and perp.funding_ann_pct > 35.0:
            continue
        if side == "SHORT" and perp.funding_ann_pct < -35.0:
            continue

        intents.append(
            ctx.intent.open_perp(
                coin=coin,
                side=side,
                notional_usd=round(min(130.0, ctx.account.equity_usd * 0.20), 2),
                max_leverage=1.5,
                hard_stop_pct=hard_stop,
                reason=f"whale_flow_{side.lower()}_{netflow / 1e6:+.2f}M",
            )
        )
    return intents
