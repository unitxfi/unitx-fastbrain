"""Strategy 13: Major Relative-Strength Long/Short Rotation Pairs (Beta-Suppressed).

Computes cross-sectional 15m + 24h composite relative strength across liquid majors
(BTC/ETH/SOL/HYPE). Pairs a LONG on the strongest leader with a SHORT on the weakest laggard
when cross-sectional dispersion clears threshold, suppressing directional market beta.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

PAIR_UNIVERSE = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "min_dispersion_pct",
        "label_zh": "强弱轮动最小分化度 (%)",
        "label_en": "Min Leader-Laggard Spread (%)",
        "type": "float",
        "min": 0.6,
        "max": 5.0,
        "step": 0.2,
        "default": 1.5,
        "unit": "%",
        "desc_zh": "最强领涨币与最弱滞涨币的综合强弱差超过此值才建配对仓",
        "desc_en": "Minimum composite return gap between strongest and weakest major to enter pair",
    },
    {
        "key": "pair_leg_alloc_pct",
        "label_zh": "单腿配对仓位占比 (%)",
        "label_en": "Per-Leg Pair Allocation (%)",
        "type": "float",
        "min": 8.0,
        "max": 30.0,
        "step": 2.0,
        "default": 15.0,
        "unit": "%",
        "desc_zh": "多强腿与空弱腿各自占用的净值比例，保持双边等额中性",
        "desc_en": "Equal equity fraction assigned to each side of the long/short pair",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "单腿硬止损 (%)",
        "label_en": "Per-Leg Hard Stop (%)",
        "type": "float",
        "min": 1.0,
        "max": 3.0,
        "step": 0.2,
        "default": 1.8,
        "unit": "%",
        "desc_zh": "防止单边黑天鹅造成配对腿脱钩的底层硬止损",
        "desc_en": "Per-leg native L1 stop preventing pair divergence blowups",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "实时对 BTC/ETH/SOL/HYPE 做横截面强弱打分，当强弱分化超 1.5% 且绿灯时，等额做多最强、做空最弱。",
        "stop_loss": "双腿均锁 1.5x 低杠杆与 1.8% 原生硬止损，强弱关系逆转立即双向平仓。",
        "profit_lock": "配对任一腿浮盈超 +0.8% 自动推保本止损，剥离大盘涨跌稳吃 Alpha 差。",
    },
    "en": {
        "entry": "Ranks majors cross-sectionally and pairs equal-notional LONG leader vs SHORT laggard above 1.5% dispersion.",
        "stop_loss": "Caps both legs at 1.5x with 1.8% native stops and unwinds immediately if ranking flips.",
        "profit_lock": "Locks profitable legs to breakeven at +0.8% while suppressing broad market beta.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 120.0:
        return intents

    min_disp = _param(ctx, "min_dispersion_pct", 1.5, 0.6, 5.0)
    leg_ratio = _param(ctx, "pair_leg_alloc_pct", 15.0, 8.0, 30.0) / 100.0
    hard_stop = _param(ctx, "hard_stop_pct", 1.8, 1.0, 3.0)

    scores: list[tuple[float, str]] = []
    for coin in PAIR_UNIVERSE:
        perp = ctx.perp(coin)
        if perp is None or not (math.isfinite(perp.change_15m_pct) and math.isfinite(perp.change_24h_pct)):
            continue
        if ctx.sensum(coin).is_red:
            continue
        composite = perp.change_15m_pct * 0.7 + perp.change_24h_pct * 0.3
        scores.append((composite, coin))

    if len(scores) < 2:
        return intents
    scores.sort(key=lambda x: x[0])
    weak_score, laggard = scores[0]
    strong_score, leader = scores[-1]
    spread = strong_score - weak_score

    # Protect / unwind existing pair legs if leadership flips or profit hits lock
    for coin, pos in ctx.positions.items():
        if pos.unrealized_pnl_pct >= 0.8:
            intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="pairs_leg_lock"))
        elif pos.side == "LONG" and coin == laggard and spread >= min_disp * 0.6:
            intents.append(ctx.intent.close_perp(coin, pct=1.0, reason="pairs_leadership_flipped"))
        elif pos.side == "SHORT" and coin == leader and spread >= min_disp * 0.6:
            intents.append(ctx.intent.close_perp(coin, pct=1.0, reason="pairs_leadership_flipped"))

    if ctx.positions or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
        return intents

    if spread >= min_disp and leader != laggard:
        leg_usd = round(min(150.0, ctx.account.equity_usd * leg_ratio), 2)
        if leg_usd >= 20.0:
            intents.append(
                ctx.intent.open_perp(
                    coin=leader,
                    side="LONG",
                    notional_usd=leg_usd,
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"rs_pair_long_spread_{spread:.2f}pct",
                )
            )
            intents.append(
                ctx.intent.open_perp(
                    coin=laggard,
                    side="SHORT",
                    notional_usd=leg_usd,
                    max_leverage=1.5,
                    hard_stop_pct=hard_stop,
                    reason=f"rs_pair_short_spread_{spread:.2f}pct",
                )
            )
    return intents
