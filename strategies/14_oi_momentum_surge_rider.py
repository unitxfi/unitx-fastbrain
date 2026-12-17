"""Strategy 14: Open-Interest Expansion & Price Momentum Surge Rider.

Tracks open_interest_usd delta in ctx.state alongside 5m directional price impulse. Enters
only when fresh capital (rising OI) confirms price direction while funding remains uncrowded,
filtering out short-covering dead-cat bounces and crowded retail squeezes.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

OI_COINS = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "min_oi_growth_pct",
        "label_zh": "持仓量(OI)单步增幅 (%)",
        "label_en": "Min OI Expansion (%)",
        "type": "float",
        "min": 0.5,
        "max": 8.0,
        "step": 0.5,
        "default": 1.5,
        "unit": "%",
        "desc_zh": "合约未平仓量同步放大超过此值才确认真资金进场而非空头回补",
        "desc_en": "Minimum open-interest expansion confirming fresh directional capital",
    },
    {
        "key": "min_price_impulse_pct",
        "label_zh": "量价点火 5m 涨跌幅 (%)",
        "label_en": "Min 5m Price Impulse (%)",
        "type": "float",
        "min": 0.3,
        "max": 2.5,
        "step": 0.1,
        "default": 0.65,
        "unit": "%",
        "desc_zh": "与 OI 放大共振的最小 5 分钟价格推力",
        "desc_en": "Minimum 5-minute price move accompanying OI expansion",
    },
    {
        "key": "max_funding_crowding_pct",
        "label_zh": "拥挤资金费率红线 (%)",
        "label_en": "Max Crowded Funding APY (%)",
        "type": "float",
        "min": 20.0,
        "max": 120.0,
        "step": 5.0,
        "default": 45.0,
        "unit": "%",
        "desc_zh": "资金费率过热拥挤时拒绝追高/杀跌，避免接最后一棒",
        "desc_en": "Reject entries when annualized funding exceeds this crowding ceiling",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "当合约持仓量（OI）突然放大超 1.5% 且价格同步突破、资金费率尚未过热、无红灯时顺势追击机构流。",
        "stop_loss": "开仓即锁 1.6% 原生硬止损，若资金费率过热反噬或 Sensum 变红立刻防守。",
        "profit_lock": "冲高浮盈超 +0.75% 自动把止损推进保本位，吃下主升浪不吐回。",
    },
    "en": {
        "entry": "Rides institutional flow when open interest expands >=1.5% alongside 5m impulse with uncrowded funding.",
        "stop_loss": "Enforces 1.6% native hard stop and refuses crowded retail chase setups.",
        "profit_lock": "Locks breakeven stop once unrealized PnL clears +0.75%.",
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

    min_oi_pct = _param(ctx, "min_oi_growth_pct", 1.5, 0.5, 8.0)
    min_px_imp = _param(ctx, "min_price_impulse_pct", 0.65, 0.3, 2.5)
    max_fund = _param(ctx, "max_funding_crowding_pct", 45.0, 20.0, 120.0)

    for coin in OI_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        oi_key = f"prev_oi:{coin}"
        prev_oi = float(ctx.state.get(oi_key, 0.0))
        cur_oi = perp.open_interest_usd if math.isfinite(perp.open_interest_usd) else 0.0
        oi_delta_pct = ((cur_oi - prev_oi) / prev_oi) * 100.0 if (prev_oi > 0.0 and cur_oi > 0.0) else 0.0
        if cur_oi > 0.0:
            ctx.state[oi_key] = cur_oi

        pos = ctx.position(coin)
        intel = ctx.sensum(coin)
        if pos is not None:
            if pos.unrealized_pnl_pct >= 0.75:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="oi_surge_lock"))
            elif intel.is_red and pos.unrealized_pnl_pct <= -0.9:
                intents.append(ctx.intent.close_perp(coin, pct=0.5, reason="oi_surge_red_trim"))
            continue

        if intel.is_red or ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if not (math.isfinite(perp.change_5m_pct) and math.isfinite(perp.funding_ann_pct)):
            continue
        if abs(perp.funding_ann_pct) > max_fund or len(ctx.positions) >= 2:
            continue

        if oi_delta_pct >= min_oi_pct and abs(perp.change_5m_pct) >= min_px_imp:
            side = "LONG" if perp.change_5m_pct > 0 else "SHORT"
            if side == "LONG" and ctx.tail_risk(coin).p05_pct <= -9.5:
                continue
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side=side,
                    notional_usd=round(min(130.0, ctx.account.equity_usd * 0.20), 2),
                    max_leverage=1.5,
                    hard_stop_pct=1.6,
                    reason=f"oi_surge_{side.lower()}_oi+{oi_delta_pct:.1f}pct_px{perp.change_5m_pct:+.2f}pct",
                )
            )
    return intents
