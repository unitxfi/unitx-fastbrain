"""Strategy 15: Base On-Chain US Equity (NVDAc / TSLAc / AAPLc / MSTRc) Open-Session Momentum.

Tailored for UnitX's Base B20 programmable US stock & equity-perp ecosystem: activates during
the high-liquidity New York cash open window (UTC 13:30-16:30 or custom session signal),
entering clean post-open momentum gated by Sensum SEC/8-K risk light and P05 tail bounds.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

EQUITY_SYMBOLS = ("NVDA", "TSLA", "AAPL", "MSTR", "NVDAC", "TSLAC", "AAPLC", "MSTRC")

PARAMS_SCHEMA = [
    {
        "key": "open_momentum_pct",
        "label_zh": "美股开盘动量阈值 (%)",
        "label_en": "NY Open Momentum Threshold (%)",
        "type": "float",
        "min": 0.4,
        "max": 3.5,
        "step": 0.1,
        "default": 0.9,
        "unit": "%",
        "desc_zh": "美股开盘窗口内 15 分钟涨跌幅超过此值且 SEC/Sensum 绿灯才顺势入场",
        "desc_en": "Minimum 15m directional impulse during NY open window to enter",
    },
    {
        "key": "max_spread_bps",
        "label_zh": "美股链上滑点上限 (bps)",
        "label_en": "Max Equity Spread (bps)",
        "type": "float",
        "min": 2.0,
        "max": 25.0,
        "step": 1.0,
        "default": 10.0,
        "unit": "bps",
        "desc_zh": "盘前/盘后深度不足、点差过宽时自动观望不成交",
        "desc_en": "Avoid thin off-hours books whenever spread exceeds this cap",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "美股标的硬止损 (%)",
        "label_en": "Equity Hard Stop (%)",
        "type": "float",
        "min": 0.8,
        "max": 3.5,
        "step": 0.1,
        "default": 1.5,
        "unit": "%",
        "desc_zh": "防范财报/宏观突袭反转的原生硬止损线",
        "desc_en": "Native L1 hard stop guarding against earnings or headline whipsaws",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "仅在美股高流动性开盘窗口（UTC 13:30–16:30）捕捉 NVDA/TSLA/AAPL/MSTR 顺势动量，严格受 Sensum SEC 风险灯把关。",
        "stop_loss": "点差超 10bps 拒单，每笔严格 1.5x 低杠杆并挂载 1.5% 原生硬止损。",
        "profit_lock": "开盘冲出 +0.8% 浮盈立即推进保本棘轮，尾盘流动性回落自动收紧防守。",
    },
    "en": {
        "entry": "Captures NVDA/TSLA/AAPL/MSTR opening-session momentum (UTC 13:30-16:30) gated by Sensum SEC light.",
        "stop_loss": "Skips wide spreads (>10bps) and enforces 1.5x max leverage with a 1.5% native hard stop.",
        "profit_lock": "Locks gains at +0.8% via breakeven ratchet and tightens stops as session liquidity fades.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def _in_ny_open_window(ctx: UnitXContext) -> bool:
    session_sig = ctx.custom_signals.get("us_equity_session", {}) if isinstance(ctx.custom_signals, dict) else {}
    if isinstance(session_sig, dict) and "is_open_window" in session_sig:
        return bool(session_sig["is_open_window"])
    # UTC seconds within day: 13:30 (48600) -> 16:30 (59400)
    secs_in_day = (ctx.ts_ms // 1000) % 86400
    return 48_600 <= secs_in_day <= 59_400


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 80.0:
        return intents

    mom_thresh = _param(ctx, "open_momentum_pct", 0.9, 0.4, 3.5)
    max_spread = _param(ctx, "max_spread_bps", 10.0, 2.0, 25.0)
    hard_stop = _param(ctx, "hard_stop_pct", 1.5, 0.8, 3.5)
    in_session = _in_ny_open_window(ctx)

    for sym in EQUITY_SYMBOLS:
        perp = ctx.perp(sym)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        pos = ctx.position(sym)
        intel = ctx.sensum(sym)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.8 or (not in_session and pos.unrealized_pnl_pct >= 0.3):
                intents.append(ctx.intent.tighten_stop(sym, mode="BREAKEVEN", reason="us_equity_session_lock"))
            elif intel.is_red and pos.unrealized_pnl_pct <= -0.8:
                intents.append(ctx.intent.close_perp(sym, pct=1.0, reason="us_equity_sec_red_exit"))
            continue

        if not in_session or intel.is_red or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if not (math.isfinite(perp.change_15m_pct) and math.isfinite(perp.spread_bps)):
            continue
        if perp.spread_bps > max_spread or len(ctx.positions) >= 2:
            continue

        risk = ctx.tail_risk(sym)
        if perp.change_15m_pct >= mom_thresh and risk.p05_pct > -8.5:
            intents.append(
                ctx.intent.open_perp(
                    coin=sym,
                    side="LONG",
                    notional_usd=round(min(150.0, ctx.account.equity_usd * 0.22), 2),
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"ny_open_long_{sym}_{perp.change_15m_pct:+.2f}pct",
                )
            )
        elif perp.change_15m_pct <= -mom_thresh and risk.skew <= 0.0:
            intents.append(
                ctx.intent.open_perp(
                    coin=sym,
                    side="SHORT",
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.18), 2),
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"ny_open_short_{sym}_{perp.change_15m_pct:+.2f}pct",
                )
            )
    return intents
