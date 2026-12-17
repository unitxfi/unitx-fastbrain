"""Strategy 12: Donchian Channel Breakout + Monotonic Trailing Ratchet.

Tracks a rolling N-bar high/low price channel per major asset in ctx.state. Enters clean
channel breakouts confirmed by liquidity (open interest floor) and Sensum gate, trailing
profitable legs upward monotonically while cutting failed channel re-entries promptly.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

CHANNEL_COINS = ("BTC", "ETH", "SOL")

PARAMS_SCHEMA = [
    {
        "key": "channel_lookback",
        "label_zh": "通道回看窗口 (K线数)",
        "label_en": "Channel Lookback Window",
        "type": "int",
        "min": 3,
        "max": 20,
        "step": 1,
        "default": 5,
        "unit": "bars",
        "desc_zh": "计算近期箱体最高/最低点的滚动窗口长度",
        "desc_en": "Number of prior ticks defining the Donchian high/low breakout channel",
    },
    {
        "key": "breakout_buffer_bps",
        "label_zh": "突破确认缓冲 (bps)",
        "label_en": "Breakout Buffer (bps)",
        "type": "float",
        "min": 5.0,
        "max": 50.0,
        "step": 5.0,
        "default": 15.0,
        "unit": "bps",
        "desc_zh": "价格站上通道上沿/跌破下沿超过此缓冲才确认真突破",
        "desc_en": "Minimum basis-point clearance beyond channel band to filter noise",
    },
    {
        "key": "trail_trigger_pct",
        "label_zh": "追踪棘轮锁盈线 (%)",
        "label_en": "Trailing Ratchet Trigger (%)",
        "type": "float",
        "min": 0.4,
        "max": 3.0,
        "step": 0.1,
        "default": 0.8,
        "unit": "%",
        "desc_zh": "突破后浮盈达到此比例立刻收紧止损锁住利润",
        "desc_en": "Unrealized gain threshold to activate monotonic stop tightening",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "监控主流币滚动箱体上下沿，价格有效突破并超出 15bps 缓冲且无红灯时顺势突破进场。",
        "stop_loss": "开仓即锁 1.6% 原生硬止损，若跌回箱体中轴且浮亏则提前撤退。",
        "profit_lock": "盈利达 +0.8% 后单向推进追踪止盈棘轮，让趋势利润奔跑且守住回撤。",
    },
    "en": {
        "entry": "Enters Donchian channel breakouts clearing a 15bps buffer under green risk light.",
        "stop_loss": "Enforces a 1.6% native stop and exits early if price fails back inside the channel midpoint.",
        "profit_lock": "Engages monotonic trailing stop tightening once breakout gains reach +0.8%.",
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

    lookback = int(_param(ctx, "channel_lookback", 5.0, 3.0, 20.0))
    buf_ratio = _param(ctx, "breakout_buffer_bps", 15.0, 5.0, 50.0) / 10_000.0
    trail_pct = _param(ctx, "trail_trigger_pct", 0.8, 0.4, 3.0)

    for coin in CHANNEL_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        wk = f"donchian:{coin}"
        window = [float(x) for x in ctx.state.get(wk, []) if isinstance(x, (int, float)) and math.isfinite(x) and x > 0]
        hi = max(window) if len(window) >= lookback else 0.0
        lo = min(window) if len(window) >= lookback else 0.0
        mid = (hi + lo) * 0.5 if hi > 0 else perp.mark_px
        window.append(perp.mark_px)
        ctx.state[wk] = window[-lookback:]

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= trail_pct:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="donchian_trail_lock"))
            elif pos.side == "LONG" and perp.mark_px < mid and pos.unrealized_pnl_pct < -0.5:
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason="donchian_mid_failure"))
            elif pos.side == "SHORT" and perp.mark_px > mid and pos.unrealized_pnl_pct < -0.5:
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason="donchian_mid_failure"))
            continue

        if hi <= 0.0 or intel.is_red or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if perp.open_interest_usd > 0 and perp.open_interest_usd < 5_000_000.0:
            continue

        if perp.mark_px >= hi * (1.0 + buf_ratio) and ctx.tail_risk(coin).p05_pct > -9.5:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="LONG",
                    notional_usd=round(min(140.0, ctx.account.equity_usd * 0.22), 2),
                    max_leverage=2.0,
                    hard_stop_pct=1.6,
                    reason=f"donchian_up_breakout_{perp.mark_px:.2f}_gt_{hi:.2f}",
                )
            )
        elif perp.mark_px <= lo * (1.0 - buf_ratio) and ctx.tail_risk(coin).skew <= 0.1:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="SHORT",
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.20), 2),
                    max_leverage=1.5,
                    hard_stop_pct=1.6,
                    reason=f"donchian_down_breakout_{perp.mark_px:.2f}_lt_{lo:.2f}",
                )
            )
    return intents
