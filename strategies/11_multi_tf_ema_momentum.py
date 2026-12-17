"""Strategy 11: Multi-Timeframe EMA Confluence Momentum Rider.

Maintains fast & slow exponential moving averages per coin in ctx.state and aligns short-term
5m & 15m directional slope before entering trend moves. Exits cleanly on fast/slow cross-under
so trend profits are preserved without overtrading sideways chop.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

MOMENTUM_COINS = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "min_slope_15m_pct",
        "label_zh": "15m 趋势共振最低斜率 (%)",
        "label_en": "Min 15m Trend Slope (%)",
        "type": "float",
        "min": 0.3,
        "max": 2.5,
        "step": 0.1,
        "default": 0.65,
        "unit": "%",
        "desc_zh": "15 分钟趋势涨幅/跌幅超过此值且快慢均线多空排列才顺势进场",
        "desc_en": "Minimum 15m directional slope aligned with fast/slow EMA to enter",
    },
    {
        "key": "ema_gap_bps",
        "label_zh": "快慢均线最小开口 (bps)",
        "label_en": "Min Fast/Slow EMA Spread (bps)",
        "type": "float",
        "min": 5.0,
        "max": 60.0,
        "step": 5.0,
        "default": 15.0,
        "unit": "bps",
        "desc_zh": "过滤横盘均线粘合假信号，仅在趋势开口清晰时入场",
        "desc_en": "Minimum fast-vs-slow EMA separation to filter choppy markets",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "趋势止损距离 (%)",
        "label_en": "Trend Hard Stop (%)",
        "type": "float",
        "min": 1.0,
        "max": 3.5,
        "step": 0.2,
        "default": 1.8,
        "unit": "%",
        "desc_zh": "单笔趋势仓位的交易所底层硬止损比例",
        "desc_en": "Native L1 stop distance on every trend position",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "快慢均线开口超 15bps 且 5m/15m 方向同频共振、无 Sensum 红灯时顺势追击趋势。",
        "stop_loss": "开仓即锁 1.8% 原生硬止损，均线拐头死叉/金叉反转时立刻平仓离场。",
        "profit_lock": "趋势走出 +0.9% 以上浮盈后，自动启动保本棘轮锁住波段利润。",
    },
    "en": {
        "entry": "Enters trends only when fast/slow EMA spread exceeds 15bps and 5m/15m slopes agree under GREEN light.",
        "stop_loss": "Attaches 1.8% native hard stop and exits cleanly upon EMA cross reversal.",
        "profit_lock": "Locks trend gains via breakeven ratchet once unrealized PnL clears +0.9%.",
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

    min_slope = _param(ctx, "min_slope_15m_pct", 0.65, 0.3, 2.5)
    min_gap_bps = _param(ctx, "ema_gap_bps", 15.0, 5.0, 60.0)
    hard_stop = _param(ctx, "hard_stop_pct", 1.8, 1.0, 3.5)

    for coin in MOMENTUM_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        fk = f"ema_fast:{coin}"
        sk = f"ema_slow:{coin}"
        fast = float(ctx.state.get(fk, perp.mark_px))
        slow = float(ctx.state.get(sk, perp.mark_px))
        if not (math.isfinite(fast) and math.isfinite(slow)):
            fast, slow = perp.mark_px, perp.mark_px
        fast = fast * 0.65 + perp.mark_px * 0.35
        slow = slow * 0.88 + perp.mark_px * 0.12
        ctx.state[fk] = fast
        ctx.state[sk] = slow
        gap_bps = ((fast - slow) / slow) * 10_000.0 if slow > 0 else 0.0

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            reversed_long = pos.side == "LONG" and gap_bps < -min_gap_bps * 0.5
            reversed_short = pos.side == "SHORT" and gap_bps > min_gap_bps * 0.5
            if reversed_long or reversed_short:
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason=f"ema_cross_exit_{gap_bps:+.1f}bps"))
            elif pos.unrealized_pnl_pct >= 0.9:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="ema_trend_lock"))
            continue

        if intel.is_red or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if not (math.isfinite(perp.change_5m_pct) and math.isfinite(perp.change_15m_pct)):
            continue
        if perp.spread_bps > 8.0 or len(ctx.positions) >= 2:
            continue

        risk = ctx.tail_risk(coin)
        if gap_bps >= min_gap_bps and perp.change_15m_pct >= min_slope and perp.change_5m_pct > 0.15 and risk.p05_pct > -9.0:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="LONG",
                    notional_usd=round(min(140.0, ctx.account.equity_usd * 0.22), 2),
                    max_leverage=min(2.0, ctx.brain.target_max_leverage),
                    hard_stop_pct=hard_stop,
                    reason=f"ema_long_gap{gap_bps:.0f}bps_15m{perp.change_15m_pct:.2f}pct",
                )
            )
        elif gap_bps <= -min_gap_bps and perp.change_15m_pct <= -min_slope and perp.change_5m_pct < -0.15 and risk.skew <= 0.15:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="SHORT",
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.20), 2),
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"ema_short_gap{gap_bps:.0f}bps_15m{perp.change_15m_pct:.2f}pct",
                )
            )
    return intents
