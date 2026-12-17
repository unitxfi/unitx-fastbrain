"""Strategy 01: Overnight Crash Protection & Two-Phase Breakeven Ratchet Shield.

Zero-entry defensive exoskeleton for traders holding overnight perp positions: automatically
tightens stops to breakeven on Sensum RED alerts, tail-risk spikes, or Quant-Brain warnings,
and cuts half exposure on underwater positions during confirmed red-light shocks.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PARAMS_SCHEMA = [
    {
        "key": "tail_p05_trigger_pct",
        "label_zh": "尾险收紧触发线 (%)",
        "label_en": "Tail-Risk P05 Trigger (%)",
        "type": "float",
        "min": -14.0,
        "max": -4.0,
        "step": 0.5,
        "default": -8.5,
        "unit": "%",
        "desc_zh": "5% 分位极端下行风险深于此值时立刻收紧止损",
        "desc_en": "Tighten stops immediately once P05 downside tail breaches this threshold",
    },
    {
        "key": "breakeven_min_pnl_pct",
        "label_zh": "保本锁盈起步浮盈 (%)",
        "label_en": "Breakeven Lock Min PnL (%)",
        "type": "float",
        "min": 0.15,
        "max": 2.0,
        "step": 0.05,
        "default": 0.25,
        "unit": "%",
        "desc_zh": "触发风控警报且仓位浮盈超过此值时，立刻锁死保本止损",
        "desc_en": "Minimum unrealized profit required to snap stop to breakeven under alert",
    },
    {
        "key": "red_light_cut_loss_pct",
        "label_zh": "红灯半仓减险线 (%)",
        "label_en": "Red-Light Half-Cut Loss (%)",
        "type": "float",
        "min": -3.0,
        "max": -0.5,
        "step": 0.1,
        "default": -1.2,
        "unit": "%",
        "desc_zh": "黑天鹅红灯亮起且持仓亏损超过此值时先砍一半仓位防穿仓",
        "desc_en": "Cut 50% size when Sensum flips RED and unrealized loss breaches this mark",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "绝不替你乱开新仓，100% 专注守护你账户里已有的合约持仓。",
        "stop_loss": "实时监测黑天鹅红灯与极端尾险，浮亏触发红灯立刻先砍半仓保命。",
        "profit_lock": "只要仓位有浮盈且遭遇风险升温，毫秒级把止损推至保本位锁死利润。",
    },
    "en": {
        "entry": "Zero autonomous entries; strictly protects existing open perp positions 24/7.",
        "stop_loss": "Cuts 50% exposure immediately if Sensum flips RED while underwater past loss threshold.",
        "profit_lock": "Snaps stops to breakeven on profitable positions the instant tail risk or alerts spike.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    tail_trigger = _param(ctx, "tail_p05_trigger_pct", -8.5, -14.0, -4.0)
    be_min_pnl = _param(ctx, "breakeven_min_pnl_pct", 0.25, 0.15, 2.0)
    cut_loss_pct = _param(ctx, "red_light_cut_loss_pct", -1.2, -3.0, -0.5)

    for coin, pos in ctx.positions.items():
        if not math.isfinite(pos.unrealized_pnl_pct):
            continue
        intel = ctx.sensum(coin)
        risk = ctx.tail_risk(coin)
        risk_alert = (
            intel.is_red
            or (math.isfinite(risk.p05_pct) and risk.p05_pct <= tail_trigger)
            or ctx.brain.action in ("TIGHTEN_RATCHET", "EMERGENCY_DERISK")
        )

        if risk_alert:
            if pos.unrealized_pnl_pct >= be_min_pnl:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="overnight_risk_tighten"))
            elif intel.is_red and pos.unrealized_pnl_pct <= cut_loss_pct:
                intents.append(ctx.intent.close_perp(coin, pct=0.5, reason="red_light_half_derisk"))
    return intents
