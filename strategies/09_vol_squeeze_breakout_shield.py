"""Strategy 09: Volatility Compression Squeeze Breakout + Asymmetric Shield.

Monitors realized tick-to-tick return dispersion (standard deviation in ctx.state). When
volatility compresses into a tight squeeze and subsequently expands with directional impulse
and favorable tail skew, enters with an asymmetric tight stop and instant breakeven ratchet.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

SQUEEZE_COINS = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "squeeze_vol_max_pct",
        "label_zh": "缩量压缩波动上限 (%)",
        "label_en": "Squeeze Realized Vol Cap (%)",
        "type": "float",
        "min": 0.15,
        "max": 1.2,
        "step": 0.05,
        "default": 0.45,
        "unit": "%",
        "desc_zh": "前期窗口波动率收敛到此值以内，才确认蓄势压缩形态",
        "desc_en": "Prior rolling return volatility must sit below this cap to confirm a squeeze",
    },
    {
        "key": "breakout_impulse_pct",
        "label_zh": "突破点火 5m 涨跌幅 (%)",
        "label_en": "Breakout 5m Impulse (%)",
        "type": "float",
        "min": 0.4,
        "max": 2.5,
        "step": 0.1,
        "default": 0.85,
        "unit": "%",
        "desc_zh": "缩量后 5 分钟突破力度超过此值时顺势跟进",
        "desc_en": "Minimum 5-minute expansion bar required to fire breakout entry",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "假突破硬止损 (%)",
        "label_en": "Fakeout Hard Stop (%)",
        "type": "float",
        "min": 0.8,
        "max": 2.5,
        "step": 0.1,
        "default": 1.4,
        "unit": "%",
        "desc_zh": "针对假突破迅速认赔离场的非对称紧止损",
        "desc_en": "Tight asymmetric L1 stop to cut false breakouts immediately",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "等待主流币波动率极致收敛压缩后，在 5 分钟放量突破点火且 Sensum 绿灯时顺势入场。",
        "stop_loss": "采用 1.4% 紧止损防范假突破回砸，遇红灯立即停止开仓并保护已有仓位。",
        "profit_lock": "突破脱离成本区 +0.6% 即触发保本棘轮，防止盈利变亏损。",
    },
    "en": {
        "entry": "Waits for rolling volatility compression then enters directional 5m expansion breakouts under GREEN light.",
        "stop_loss": "Uses a tight 1.4% native stop to invalidate fakeouts immediately.",
        "profit_lock": "Locks breakeven ratchet once post-breakout PnL exceeds +0.6%.",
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

    vol_cap = _param(ctx, "squeeze_vol_max_pct", 0.45, 0.15, 1.2)
    impulse = _param(ctx, "breakout_impulse_pct", 0.85, 0.4, 2.5)
    hard_stop = _param(ctx, "hard_stop_pct", 1.4, 0.8, 2.5)

    for coin in SQUEEZE_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.change_5m_pct) or not math.isfinite(perp.mark_px) or perp.mark_px <= 0:
            continue

        hist_key = f"sq_hist:{coin}"
        hist = list(ctx.state.get(hist_key, []))
        prev_vol = 99.0
        if len(hist) >= 3:
            mean_r = sum(hist) / len(hist)
            var_r = sum((x - mean_r) ** 2 for x in hist) / len(hist)
            prev_vol = math.sqrt(max(0.0, var_r))
        hist.append(perp.change_5m_pct)
        ctx.state[hist_key] = hist[-6:]

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.6:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="squeeze_breakout_lock"))
            elif intel.is_red and pos.unrealized_pnl_pct < -0.8:
                intents.append(ctx.intent.close_perp(coin, pct=0.5, reason="squeeze_red_trim"))
            continue

        if intel.is_red or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if prev_vol > vol_cap:
            continue

        risk = ctx.tail_risk(coin)
        if perp.change_5m_pct >= impulse and risk.p05_pct > -9.0:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="LONG",
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.22), 2),
                    max_leverage=2.0,
                    hard_stop_pct=hard_stop,
                    reason=f"vol_squeeze_long_vol{prev_vol:.2f}_imp{perp.change_5m_pct:.2f}",
                )
            )
        elif perp.change_5m_pct <= -impulse and risk.skew <= 0.1:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="SHORT",
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.22), 2),
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"vol_squeeze_short_vol{prev_vol:.2f}_imp{perp.change_5m_pct:.2f}",
                )
            )
    return intents
