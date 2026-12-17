"""Strategy 06: Multi-Asset Positive Funding Carry Harvester (Anti-Friction Ranked).

Ranks liquid majors by net annualized funding carry after spread drag, opening a bounded 1x
short on the top carry asset when Sensum is GREEN and tail skew is calm. Automatically unwinds
if funding decays below the exit floor so capital is never trapped paying negative carry.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

CARRY_UNIVERSE = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "min_funding_ann_pct",
        "label_zh": "开仓最低年化费率 (%)",
        "label_en": "Min Entry Funding APY (%)",
        "type": "float",
        "min": 8.0,
        "max": 60.0,
        "step": 2.0,
        "default": 18.0,
        "unit": "%",
        "desc_zh": "永续资金费率年化超过此门槛且足以覆盖 15bps 摩擦才建仓吃息",
        "desc_en": "Minimum positive annualized funding rate required to open a carry short",
    },
    {
        "key": "exit_funding_ann_pct",
        "label_zh": "费率衰减退出线 (%)",
        "label_en": "Carry Exit Floor (%)",
        "type": "float",
        "min": -10.0,
        "max": 10.0,
        "step": 1.0,
        "default": 2.0,
        "unit": "%",
        "desc_zh": "资金费率回落至该阈值以下时主动平仓落袋",
        "desc_en": "Close carry leg cleanly once annualized funding cools below this floor",
    },
    {
        "key": "max_spread_bps",
        "label_zh": "最大容忍盘口价差 (bps)",
        "label_en": "Max Entry Spread (bps)",
        "type": "float",
        "min": 1.0,
        "max": 15.0,
        "step": 0.5,
        "default": 6.0,
        "unit": "bps",
        "desc_zh": "盘口点差过宽时暂停进场，杜绝滑点吃掉利息",
        "desc_en": "Skip entries when orderbook spread exceeds this friction budget",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "实时扫描 BTC/ETH/SOL/HYPE 资金费率排行，挑出扣除点差后年化最高且绿灯的品种建立 1x 空单收息。",
        "stop_loss": "严格锁定 1x 杠杆并挂 1.8% 原生硬止损，Sensum 红灯或短期暴涨逼空时迅速防守。",
        "profit_lock": "当目标币种资金费率衰减到退出线以下自动平仓，把已收资金费落袋为安。",
    },
    "en": {
        "entry": "Ranks liquid majors by net positive funding APY minus spread drag and shorts the top asset at 1x.",
        "stop_loss": "Hard-caps at 1x leverage with a 1.8% native stop; tightens immediately on squeeze or RED light.",
        "profit_lock": "Unwinds automatically when funding cools below exit floor to preserve harvested carry.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 100.0:
        return intents
    if ctx.account.daily_drawdown_pct <= -3.5:
        return intents

    min_funding = _param(ctx, "min_funding_ann_pct", 18.0, 8.0, 60.0)
    exit_funding = _param(ctx, "exit_funding_ann_pct", 2.0, -10.0, 10.0)
    max_spread = _param(ctx, "max_spread_bps", 6.0, 1.0, 15.0)

    # 1. Manage existing carry positions
    for coin, pos in ctx.positions.items():
        perp = ctx.perp(coin)
        intel = ctx.sensum(coin)
        if perp is None or not math.isfinite(perp.funding_ann_pct):
            continue
        if pos.side == "SHORT" and (perp.funding_ann_pct < exit_funding or intel.is_red):
            intents.append(
                ctx.intent.close_perp(coin, pct=1.0, reason=f"carry_exit_funding_{perp.funding_ann_pct:.1f}pct")
            )
        elif pos.unrealized_pnl_pct >= 0.6:
            intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="carry_breakeven_lock"))

    if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK") or len(ctx.positions) >= 2:
        return intents

    # 2. Rank best risk-adjusted carry opportunity
    best_coin = ""
    best_score = -1e9
    for coin in CARRY_UNIVERSE:
        if ctx.has_position(coin):
            continue
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.funding_ann_pct) or not math.isfinite(perp.spread_bps):
            continue
        if perp.spread_bps > max_spread or perp.funding_ann_pct < min_funding:
            continue
        if ctx.sensum(coin).is_red or (math.isfinite(perp.change_15m_pct) and perp.change_15m_pct > 2.2):
            continue
        risk = ctx.tail_risk(coin)
        p95_squeeze = risk.p95_pct if math.isfinite(risk.p95_pct) else 6.0
        net_score = perp.funding_ann_pct - (perp.spread_bps * 1.5) - max(0.0, p95_squeeze - 6.0) * 1.2
        if net_score > best_score:
            best_score = net_score
            best_coin = coin

    if best_coin and best_score >= min_funding * 0.75:
        notional = min(200.0, ctx.account.equity_usd * 0.25)
        intents.append(
            ctx.intent.open_perp(
                coin=best_coin,
                side="SHORT",
                notional_usd=round(notional, 2),
                max_leverage=1.0,
                hard_stop_pct=1.8,
                reason=f"funding_carry_rank1_score_{best_score:.1f}",
            )
        )
    return intents
