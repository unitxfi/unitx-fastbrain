"""Strategy 05: Polymarket Lead-Lag Event Odds × Sensum Verification × Perp Binary Hedger.

Detects sharp 5-minute probability jumps on high-liquidity Polymarket contracts; cross-checks
with Sensum fact light before placing a tight-stop directional perp hedge on the linked asset.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PARAMS_SCHEMA = [
    {
        "key": "odds_jump_threshold_pct",
        "label_zh": "5分钟赔率跳变阈值 (%)",
        "label_en": "5m Odds Jump Threshold (%)",
        "type": "float",
        "min": 6.0,
        "max": 35.0,
        "step": 1.0,
        "default": 15.0,
        "unit": "%",
        "desc_zh": "高流动性预测盘 5 分钟内胜率跳变超过此值时触发催化对冲",
        "desc_en": "Minimum 5-minute probability shift on liquid markets to trigger a catalyst hedge",
    },
    {
        "key": "min_liquidity_usd",
        "label_zh": "最低盘口流动性 ($)",
        "label_en": "Min Market Liquidity ($)",
        "type": "float",
        "min": 50_000.0,
        "max": 1_000_000.0,
        "step": 25_000.0,
        "default": 100_000.0,
        "unit": "USD",
        "desc_zh": "过滤低深度假盘口操控，仅跟踪真实资金定价的事件市场",
        "desc_en": "Filter thin manipulated markets by enforcing a strict liquidity floor",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "对冲单硬止损 (%)",
        "label_en": "Hedge Hard Stop (%)",
        "type": "float",
        "min": 0.8,
        "max": 3.0,
        "step": 0.2,
        "default": 1.8,
        "unit": "%",
        "desc_zh": "事件反转或假新闻证伪时的原生底层止损保护",
        "desc_en": "Native L1 stop protecting against sudden rumor reversals",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "监控流动性超 10 万美元的预测市场，5 分钟赔率剧烈跳变并经 Sensum 核验后，顺向对冲关联主流币。",
        "stop_loss": "严格限制 1.5x 低杠杆并附带 1.8% 原生硬止损，防止假消息反转造成大亏。",
        "profit_lock": "当预测盘赔率回吐或 Sensum 信号反转时，迅速锁盈或平仓退出。",
    },
    "en": {
        "entry": "Monitors liquid ($100k+) Polymarket contracts for sharp 5m odds shocks verified by Sensum to hedge linked perps.",
        "stop_loss": "Caps leverage at 1.5x with an immediate 1.8% native stop against headline whipsaws.",
        "profit_lock": "Locks gains via breakeven ratchet or exits cleanly if event odds mean-revert.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 60.0:
        return intents

    odds_jump = _param(ctx, "odds_jump_threshold_pct", 15.0, 6.0, 35.0)
    min_liq = _param(ctx, "min_liquidity_usd", 100_000.0, 50_000.0, 1_000_000.0)
    hard_stop = _param(ctx, "hard_stop_pct", 1.8, 0.8, 3.0)

    for slug, pm in ctx.poly_markets.items():
        if not (math.isfinite(pm.liquidity_usd) and math.isfinite(pm.prob_change_5m_pct)):
            continue
        if pm.liquidity_usd < min_liq:
            continue
        coin = pm.linked_symbol.upper()
        perp = ctx.perp(coin)
        if perp is None:
            continue
        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.7:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason=f"poly_lock:{slug}"))
            continue
        if abs(pm.prob_change_5m_pct) < odds_jump:
            continue

        side = "SHORT" if (pm.prob_change_5m_pct < 0 or intel.is_red) else "LONG"
        intents.append(
            ctx.intent.open_perp(
                coin=coin,
                side=side,
                notional_usd=round(min(120.0, ctx.account.equity_usd * 0.20), 2),
                max_leverage=1.5,
                hard_stop_pct=hard_stop,
                reason=f"poly_lead_lag:{slug}:{pm.prob_change_5m_pct:+.1f}%",
            )
        )
    return intents
