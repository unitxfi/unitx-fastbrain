"""Strategy 19: Multi-Leg Combo & Correlated Cluster Concentration Guard.

Audits hidden correlation traps across simultaneous perp positions and linked Polymarket
clusters (e.g. stacked BTC/ETH/SOL same-direction beta or overlapping macro event legs).
Trims correlated cluster overexposure and tightens stops before cascade liquidations hit.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

CORRELATED_MAJOR_BETA = ("BTC", "ETH", "SOL", "HYPE", "ARB", "AVAX", "SUI")

PARAMS_SCHEMA = [
    {
        "key": "max_cluster_notional_x",
        "label_zh": "同向高相关敞口上限 (倍净值)",
        "label_en": "Max Correlated Cluster Exposure (x Equity)",
        "type": "float",
        "min": 0.8,
        "max": 2.5,
        "step": 0.1,
        "default": 1.4,
        "unit": "x",
        "desc_zh": "同方向高相关币种合计名义仓位超过账户净值此倍数时自动降仓排雷",
        "desc_en": "Trim correlated same-direction exposure whenever cluster notional exceeds this equity multiple",
    },
    {
        "key": "max_cluster_tail_p05_pct",
        "label_zh": "组合尾险联合触发线 (%)",
        "label_en": "Cluster Tail-Risk Trigger (%)",
        "type": "float",
        "min": -14.0,
        "max": -5.0,
        "step": 0.5,
        "default": -8.0,
        "unit": "%",
        "desc_zh": "高相关组合平均 P05 尾险深于此值时立刻收紧全部止损",
        "desc_en": "Tighten all cluster stops when average P05 downside tail breaches this floor",
    },
    {
        "key": "trim_excess_pct",
        "label_zh": "超限排雷单次减仓比例 (%)",
        "label_en": "Overexposure Trim Fraction (%)",
        "type": "float",
        "min": 15.0,
        "max": 60.0,
        "step": 5.0,
        "default": 35.0,
        "unit": "%",
        "desc_zh": "识别到同向堆叠陷阱时，对最脆弱腿单次削减的仓位比例",
        "desc_en": "Fraction trimmed from the highest-tail leg when correlation concentration trips",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "多腿组合相关性排雷卫士，不主动加杠杆开新仓，专查“看似分散、实则同涨同跌”的隐藏堆叠陷阱。",
        "stop_loss": "当同向高相关币种总敞口超净值 1.4 倍且组合尾险升温时，优先削减尾险最大的弱腿 35%。",
        "profit_lock": "当关联预测盘发生同向剧烈波动或红灯共振时，同步将整个相关性簇的盈利腿锁至保本位。",
    },
    "en": {
        "entry": "Audits hidden same-direction correlation traps across stacked perp and event-linked clusters.",
        "stop_loss": "Trims 35% off the highest-tail leg whenever correlated cluster exposure breaches 1.4x equity.",
        "profit_lock": "Synchronously tightens stops across all correlated legs when cluster tail risk deepens.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not ctx.positions or not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd <= 0.0:
        return intents

    max_cluster_x = _param(ctx, "max_cluster_notional_x", 1.4, 0.8, 2.5)
    tail_trigger = _param(ctx, "max_cluster_tail_p05_pct", -8.0, -14.0, -5.0)
    trim_frac = _param(ctx, "trim_excess_pct", 35.0, 15.0, 60.0) / 100.0

    # Group open major positions by net direction ("LONG" vs "SHORT") to detect hidden stacked beta
    buckets: dict[str, list[tuple[str, float, float, float]]] = {"LONG": [], "SHORT": []}
    for coin, pos in ctx.positions.items():
        if coin.upper() not in CORRELATED_MAJOR_BETA:
            continue
        notional = abs(pos.notional_usd) if math.isfinite(pos.notional_usd) else 0.0
        p05 = ctx.tail_risk(coin).p05_pct
        p05_safe = p05 if math.isfinite(p05) else -6.0
        pnl = pos.unrealized_pnl_pct if math.isfinite(pos.unrealized_pnl_pct) else 0.0
        side_key = "LONG" if pos.side.upper() == "LONG" else "SHORT"
        buckets[side_key].append((coin, notional, p05_safe, pnl))

    # Count correlated Polymarket event legs tied to the same cluster
    linked_poly_shock = any(
        pm.linked_symbol.upper() in CORRELATED_MAJOR_BETA
        and math.isfinite(pm.prob_change_5m_pct)
        and abs(pm.prob_change_5m_pct) >= 15.0
        for pm in ctx.poly_markets.values()
    )

    for side_key, legs in buckets.items():
        if not legs:
            continue
        total_notional = sum(item[1] for item in legs)
        cluster_x = total_notional / ctx.account.equity_usd
        avg_p05 = sum(item[2] for item in legs) / len(legs)
        any_red = any(ctx.sensum(item[0]).is_red for item in legs)

        if avg_p05 <= tail_trigger or any_red or linked_poly_shock:
            for coin, _n, _p05, pnl in legs:
                if pnl >= 0.25:
                    intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason=f"combo_cluster_{side_key.lower()}_lock"))

        if cluster_x > max_cluster_x or (len(legs) >= 2 and any_red):
            # Trim the highest downside-tail leg first
            legs_by_tail = sorted(legs, key=lambda x: x[2])
            weakest_coin, _n, weakest_p05, _pnl = legs_by_tail[0]
            intents.append(
                ctx.intent.close_perp(
                    weakest_coin,
                    pct=round(trim_frac, 2),
                    reason=f"combo_corr_trim_{side_key.lower()}_x{cluster_x:.2f}_p05{weakest_p05:.1f}",
                )
            )
    return intents
