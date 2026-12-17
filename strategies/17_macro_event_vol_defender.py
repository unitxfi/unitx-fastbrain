"""Strategy 17: Pre/Post-Macro Event (FOMC / CPI) Volatility Defender.

Event-aware defensive shield: detects elevated Sensum conflict entropy, red/yellow macro
catalyst warnings, or violent prediction-market odds turbulence ahead of FOMC/CPI prints.
Preemptively tightens stops and trims leveraged exposure before binary whipsaws strike.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PARAMS_SCHEMA = [
    {
        "key": "entropy_defense_threshold",
        "label_zh": "宏观冲突熵警戒线",
        "label_en": "Macro Entropy Alert Level",
        "type": "float",
        "min": 0.40,
        "max": 0.90,
        "step": 0.05,
        "default": 0.65,
        "unit": "H",
        "desc_zh": "宏观数据发布前后消息冲突熵突破此线，提前进入防守模式",
        "desc_en": "Switch portfolio into macro defense whenever conflict entropy exceeds this mark",
    },
    {
        "key": "pre_event_trim_pct",
        "label_zh": "大事件前自动减仓比例 (%)",
        "label_en": "Pre-Event Leverage Trim (%)",
        "type": "float",
        "min": 20.0,
        "max": 80.0,
        "step": 10.0,
        "default": 50.0,
        "unit": "%",
        "desc_zh": "检测到重磅宏观冲击且账户杠杆偏高时自动削减的仓位比例",
        "desc_en": "Fraction of high-leverage exposure trimmed ahead of binary macro volatility",
    },
    {
        "key": "max_event_leverage",
        "label_zh": "事件窗口最高容忍杠杆 (x)",
        "label_en": "Max Event-Window Leverage (x)",
        "type": "float",
        "min": 1.0,
        "max": 2.5,
        "step": 0.25,
        "default": 1.25,
        "unit": "x",
        "desc_zh": "事件窗口内持仓杠杆超过此值将自动减仓防双杀插针",
        "desc_en": "Positions exceeding this leverage during macro alerts are automatically trimmed",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "宏观事件防双杀护盾，不赌 CPI/FOMC 方向，专注保护存量持仓不被上下插针扫损。",
        "stop_loss": "当消息冲突熵突破 0.65 或预测盘剧烈异动时，自动将高杠杆仓位先减半至安全区间。",
        "profit_lock": "事件公布前把所有浮盈持仓的止损立刻锁死在保本线，守住已有战果。",
    },
    "en": {
        "entry": "Pure macro-volatility shield that refuses to gamble on binary CPI/FOMC prints.",
        "stop_loss": "Trims over-leveraged positions by 50% when Sensum entropy or macro odds turbulence spikes.",
        "profit_lock": "Snaps every profitable open position to breakeven ahead of headline whipsaws.",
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

    entropy_alert = _param(ctx, "entropy_defense_threshold", 0.65, 0.40, 0.90)
    trim_frac = _param(ctx, "pre_event_trim_pct", 50.0, 20.0, 80.0) / 100.0
    max_ev_lev = _param(ctx, "max_event_leverage", 1.25, 1.0, 2.5)

    macro_sig = ctx.custom_signals.get("macro_calendar", {}) if isinstance(ctx.custom_signals, dict) else {}
    imminent_macro = bool(macro_sig.get("event_within_60m")) if isinstance(macro_sig, dict) else False
    poly_shock = any(
        math.isfinite(pm.prob_change_5m_pct) and abs(pm.prob_change_5m_pct) >= 12.0
        for pm in ctx.poly_markets.values()
    )

    for coin, pos in ctx.positions.items():
        intel = ctx.sensum(coin)
        high_entropy = math.isfinite(intel.conflict_entropy) and intel.conflict_entropy >= entropy_alert
        macro_active = imminent_macro or poly_shock or high_entropy or intel.is_red or intel.is_yellow

        if not macro_active:
            continue

        pnl = pos.unrealized_pnl_pct if math.isfinite(pos.unrealized_pnl_pct) else 0.0
        if pnl >= 0.25:
            intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="macro_event_pre_lock"))
        if pos.leverage > max_ev_lev or (intel.is_red and pnl <= -0.8):
            trim_key = f"macro_trimmed:{coin}"
            if not ctx.state.get(trim_key):
                ctx.state[trim_key] = True
                intents.append(
                    ctx.intent.close_perp(
                        coin,
                        pct=round(trim_frac, 2),
                        reason=f"macro_vol_trim_lev{pos.leverage:.2f}_H{intel.conflict_entropy:.2f}",
                    )
                )
    return intents
