"""Strategy 16: Polymarket Mispricing EV & Quarter-Kelly Cross-Market Sniper.

Evaluates expected value (EV) dislocation between liquid Polymarket event odds and linked
perpetual momentum, sizing exposure with a strict 0.25x fractional Kelly cap and rejecting
high-entropy rumor noise or thin orderbooks.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PARAMS_SCHEMA = [
    {
        "key": "min_ev_edge_pct",
        "label_zh": "最低错价期望边际 (%)",
        "label_en": "Min EV Dislocation Edge (%)",
        "type": "float",
        "min": 4.0,
        "max": 25.0,
        "step": 1.0,
        "default": 8.0,
        "unit": "%",
        "desc_zh": "估算公允概率相对预测盘隐含赔率的净优势超过此值才下注/对冲",
        "desc_en": "Minimum estimated probability edge over market odds required to trade",
    },
    {
        "key": "kelly_fraction",
        "label_zh": "凯利仓位保守系数",
        "label_en": "Fractional Kelly Multiplier",
        "type": "float",
        "min": 0.10,
        "max": 0.40,
        "step": 0.05,
        "default": 0.25,
        "unit": "x",
        "desc_zh": "默认采用 0.25x 四分之一凯利公式严格控仓，杜绝赌徒破产",
        "desc_en": "Fractional Kelly sizing cap (0.25x default) preventing over-betting",
    },
    {
        "key": "max_entropy",
        "label_zh": "最高容忍消息冲突熵",
        "label_en": "Max Sensum Conflict Entropy",
        "type": "float",
        "min": 0.25,
        "max": 0.80,
        "step": 0.05,
        "default": 0.55,
        "unit": "H",
        "desc_zh": "当全网消息真假高度冲突时拒单，只做高确定性事件错价",
        "desc_en": "Skip setups when Sensum conflict entropy signals noisy unverified rumors",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "扫描高流动性预测市场与关联永续合约的定价错位，经 Sensum 冲突熵过滤后用 0.25x 凯利公式精准算仓。",
        "stop_loss": "单笔严格上限净值 20% 与 1.5x 低杠杆，成交即锁 1.6% 原生硬止损。",
        "profit_lock": "赔率回归公允区或浮盈超 +0.8% 即刻推进保本棘轮锁利。",
    },
    "en": {
        "entry": "Identifies EV mispricings between liquid Polymarket odds and linked perps, sized via 0.25x Kelly.",
        "stop_loss": "Caps notional at 20% equity and 1.5x leverage with a 1.6% native L1 stop.",
        "profit_lock": "Locks breakeven stop once dislocation narrows or PnL hits +0.8%.",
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

    min_edge = _param(ctx, "min_ev_edge_pct", 8.0, 4.0, 25.0)
    kelly_mult = _param(ctx, "kelly_fraction", 0.25, 0.10, 0.40)
    max_entropy = _param(ctx, "max_entropy", 0.55, 0.25, 0.80)

    for slug, pm in ctx.poly_markets.items():
        if not (math.isfinite(pm.yes_prob_pct) and math.isfinite(pm.prob_change_5m_pct) and math.isfinite(pm.liquidity_usd)):
            continue
        if pm.liquidity_usd < 120_000.0 or not (5.0 <= pm.yes_prob_pct <= 95.0):
            continue

        coin = pm.linked_symbol.upper()
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.change_5m_pct):
            continue

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.8:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason=f"ev_kelly_lock:{slug}"))
            continue

        if intel.is_red or (math.isfinite(intel.conflict_entropy) and intel.conflict_entropy > max_entropy):
            continue
        if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK") or len(ctx.positions) >= 2:
            continue

        # Cross-market dislocation: prediction market repriced sharply while perp lagged behind
        implied_p = pm.yes_prob_pct / 100.0
        lag_edge_pct = abs(pm.prob_change_5m_pct) - abs(perp.change_5m_pct) * 4.0
        if lag_edge_pct < min_edge:
            continue

        # Fractional Kelly sizing bounded strictly inside [0.03, 0.20] of equity
        edge_prob = min(0.25, lag_edge_pct / 100.0)
        denom = max(0.15, 1.0 - implied_p)
        full_kelly = max(0.0, min(0.8, edge_prob / denom))
        alloc_frac = max(0.03, min(0.20, full_kelly * kelly_mult))
        notional = round(min(160.0, ctx.account.equity_usd * alloc_frac), 2)

        if notional >= 20.0:
            side = "LONG" if pm.prob_change_5m_pct > 0 else "SHORT"
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side=side,
                    notional_usd=notional,
                    max_leverage=1.5,
                    hard_stop_pct=1.6,
                    reason=f"poly_ev_kelly:{slug}:edge={lag_edge_pct:.1f}pct_k={alloc_frac:.2f}",
                )
            )
    return intents
