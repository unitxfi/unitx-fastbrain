"""Strategy 10: Portfolio Drawdown Tiered De-Risking Protector.

Pure portfolio-level defense shield (zero autonomous new entries): monitors account daily
drawdown, CVaR-95 tail severity, and Sensum conflict entropy, executing 3 progressive defense
tiers (tighten stops -> 40% trim on worst losers -> 100% emergency flat before daily limit).
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PARAMS_SCHEMA = [
    {
        "key": "tier1_dd_pct",
        "label_zh": "一级预警回撤线 (%)",
        "label_en": "Tier-1 Tighten Drawdown (%)",
        "type": "float",
        "min": -3.0,
        "max": -0.5,
        "step": 0.25,
        "default": -1.5,
        "unit": "%",
        "desc_zh": "当日回撤触及此值时，所有盈利仓自动推保本止损",
        "desc_en": "Tighten all profitable stops to breakeven once daily drawdown hits Tier 1",
    },
    {
        "key": "tier2_dd_pct",
        "label_zh": "二级半仓减险线 (%)",
        "label_en": "Tier-2 Trim Drawdown (%)",
        "type": "float",
        "min": -5.0,
        "max": -1.5,
        "step": 0.25,
        "default": -2.75,
        "unit": "%",
        "desc_zh": "当日回撤触及此值时，对亏损仓位自动削减 40% 风险敞口",
        "desc_en": "Trim 40% notional on underwater positions once daily drawdown hits Tier 2",
    },
    {
        "key": "tier3_flat_dd_pct",
        "label_zh": "三级全平保底线 (%)",
        "label_en": "Tier-3 Full-Flat Drawdown (%)",
        "type": "float",
        "min": -8.0,
        "max": -2.5,
        "step": 0.5,
        "default": -4.0,
        "unit": "%",
        "desc_zh": "当日回撤逼近此红线时全仓平掉离场，守住本金生命线",
        "desc_en": "Flatten all perp positions cleanly before daily loss breaches this hard floor",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "纯防御型组合保镖，绝不主动开仓，全天候监控账户总回撤与 CVaR 极端风险。",
        "stop_loss": "按 -1.5%（锁盈）→ -2.75%（砍 40% 亏损仓）→ -4.0%（全仓平掉）三档梯度减险，绝不拖到爆仓。",
        "profit_lock": "当市场冲突熵或 CVaR 飙升时提前收紧所有浮盈持仓的止损线。",
    },
    "en": {
        "entry": "Zero-entry portfolio guardian monitoring account drawdown, CVaR-95, and Sensum entropy.",
        "stop_loss": "Executes 3 progressive tiers (-1.5% tighten -> -2.75% cut 40% losers -> -4.0% full flat).",
        "profit_lock": "Preemptively locks profitable positions to breakeven whenever tail CVaR spikes.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not ctx.positions:
        return intents

    dd = ctx.account.daily_drawdown_pct if math.isfinite(ctx.account.daily_drawdown_pct) else 0.0
    t1 = _param(ctx, "tier1_dd_pct", -1.5, -3.0, -0.5)
    t2 = _param(ctx, "tier2_dd_pct", -2.75, -5.0, -1.5)
    t3 = _param(ctx, "tier3_flat_dd_pct", -4.0, -8.0, -2.5)

    # Sort positions worst-PnL first so highest-bleed legs get trimmed first
    ranked = sorted(
        ctx.positions.items(),
        key=lambda kv: kv[1].unrealized_pnl_pct if math.isfinite(kv[1].unrealized_pnl_pct) else 0.0,
    )

    for coin, pos in ranked:
        pnl = pos.unrealized_pnl_pct if math.isfinite(pos.unrealized_pnl_pct) else 0.0
        intel = ctx.sensum(coin)
        cvar = ctx.tail_risk(coin).cvar95_pct
        cvar_extreme = math.isfinite(cvar) and cvar <= -11.5
        high_entropy = math.isfinite(intel.conflict_entropy) and intel.conflict_entropy >= 0.78

        if dd <= t3 or (ctx.brain.action == "EMERGENCY_DERISK" and pnl <= -1.0):
            intents.append(ctx.intent.close_perp(coin, pct=1.0, reason=f"dd_tier3_flat_{dd:.2f}pct"))
        elif dd <= t2 or (intel.is_red and cvar_extreme and pnl <= -0.9):
            if pnl < 0.0:
                intents.append(ctx.intent.close_perp(coin, pct=0.4, reason=f"dd_tier2_trim40_{dd:.2f}pct"))
            elif pnl >= 0.2:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="dd_tier2_lock"))
        elif dd <= t1 or cvar_extreme or high_entropy:
            if pnl >= 0.2:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="dd_tier1_lock"))
    return intents
