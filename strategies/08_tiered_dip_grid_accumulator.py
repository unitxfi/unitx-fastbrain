"""Strategy 08: Multi-Tier Adaptive Dip Grid Accumulator (Sensum-Gated).

Tracks a rolling peak anchor per coin and accumulates in controlled spaced tiers on pullbacks
only while Sensum is GREEN and portfolio drawdown is calm. Pauses automatically on YELLOW/RED
alerts and locks gains via breakeven ratchet once rebound clears take-profit hurdle.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

GRID_COINS = ("BTC", "ETH", "SOL")

PARAMS_SCHEMA = [
    {
        "key": "tier_step_pct",
        "label_zh": "网格梯队间距 (%)",
        "label_en": "Grid Tier Step (%)",
        "type": "float",
        "min": 0.6,
        "max": 4.0,
        "step": 0.2,
        "default": 1.4,
        "unit": "%",
        "desc_zh": "每较近期高点回撤一个阶梯才允许触发下一档低吸",
        "desc_en": "Pullback distance from rolling peak required per grid tier",
    },
    {
        "key": "max_tiers",
        "label_zh": "最多分批档数",
        "label_en": "Max Grid Tiers",
        "type": "int",
        "min": 1,
        "max": 4,
        "step": 1,
        "default": 3,
        "unit": "档",
        "desc_zh": "硬限制最大加仓次数，杜绝马丁格尔式无限补仓爆仓",
        "desc_en": "Hard cap on accumulation legs to prevent martingale blowups",
    },
    {
        "key": "take_profit_pct",
        "label_zh": "反弹止盈目标 (%)",
        "label_en": "Grid Rebound Take-Profit (%)",
        "type": "float",
        "min": 0.8,
        "max": 5.0,
        "step": 0.2,
        "default": 1.6,
        "unit": "%",
        "desc_zh": "持仓反弹盈利达到该比例自动平仓落袋并重置网格",
        "desc_en": "Take profit and reset grid ladder once rebound hits this target",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "相对近期高点每回撤 1.4% 分批低吸（最多 3 档），仅在 Sensum 绿灯且非黑天鹅时段触发。",
        "stop_loss": "严格限制最多 3 档绝不无限扛单，每笔自带 2.0% 原生硬止损，黄红灯自动暂停加仓。",
        "profit_lock": "反弹盈利达 +1.6% 自动止盈重置梯队，浮盈超 +0.7% 先推保本棘轮锁利。",
    },
    "en": {
        "entry": "Accumulates in up to 3 spaced pullback tiers below rolling peak strictly under Sensum GREEN light.",
        "stop_loss": "Hard-caps tier count (no martingale) with 2.0% native hard stops and instant pause on YELLOW/RED.",
        "profit_lock": "Takes profit at +1.6% rebound and snaps breakeven ratchet once unrealized PnL clears +0.7%.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 100.0:
        return intents

    step_pct = _param(ctx, "tier_step_pct", 1.4, 0.6, 4.0)
    max_tiers = int(_param(ctx, "max_tiers", 3.0, 1.0, 4.0))
    tp_pct = _param(ctx, "take_profit_pct", 1.6, 0.8, 5.0)

    for coin in GRID_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        peak_key = f"grid_peak:{coin}"
        tier_key = f"grid_tier:{coin}"
        peak_px = float(ctx.state.get(peak_key, perp.mark_px))
        if not math.isfinite(peak_px) or perp.mark_px > peak_px:
            peak_px = perp.mark_px
            ctx.state[peak_key] = peak_px

        intel = ctx.sensum(coin)
        pos = ctx.position(coin)

        if pos is not None:
            if pos.unrealized_pnl_pct >= tp_pct:
                ctx.state[tier_key] = 0
                ctx.state[peak_key] = perp.mark_px
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason=f"grid_tp_{pos.unrealized_pnl_pct:.2f}pct"))
                continue
            if pos.unrealized_pnl_pct >= 0.7 or intel.is_red:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="grid_rebound_lock"))

        if intel.is_red or intel.is_yellow or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if ctx.account.daily_drawdown_pct <= -3.0:
            continue

        current_tier = int(ctx.state.get(tier_key, 0))
        if current_tier >= max_tiers or pos is not None:
            continue

        drawdown_from_peak = ((peak_px - perp.mark_px) / peak_px) * 100.0
        target_drop = step_pct * (current_tier + 1)
        if drawdown_from_peak >= target_drop and ctx.tail_risk(coin).p05_pct > -9.5:
            leg_usd = min(90.0, ctx.account.equity_usd * (0.12 / max(1, current_tier + 1)) * 1.5)
            if leg_usd >= 15.0:
                ctx.state[tier_key] = current_tier + 1
                intents.append(
                    ctx.intent.open_perp(
                        coin=coin,
                        side="LONG",
                        notional_usd=round(leg_usd, 2),
                        max_leverage=1.5,
                        hard_stop_pct=2.0,
                        reason=f"grid_tier_{current_tier + 1}_drop_{drawdown_from_peak:.2f}pct",
                    )
                )
    return intents
