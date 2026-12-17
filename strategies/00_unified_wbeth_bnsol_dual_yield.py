"""Strategy 00: Unified Account Dual-Yield (WBETH / BNSOL Staking + 1x Perp Short Funding).

Flagship whale & treasury template: holds liquid-staking collateral (WBETH ~3.6% / BNSOL ~6.8%)
inside a unified margin account while maintaining a matching 1x perpetual short whenever combined
annualized carry exceeds threshold and Sensum is not RED. Zero cross-exchange transfers.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

LST_BASE_STAKING_APY = {"ETH": 3.6, "SOL": 6.8}

PARAMS_SCHEMA = [
    {
        "key": "min_combined_apy_pct",
        "label_zh": "最低开仓综合年化 (%)",
        "label_en": "Min Combined APY (%)",
        "type": "float",
        "min": 4.0,
        "max": 30.0,
        "step": 0.5,
        "default": 8.0,
        "unit": "%",
        "desc_zh": "质押年化叠加永续资金费率高于此值才建立 1x 对冲空单",
        "desc_en": "Open 1x short hedge only when staking + funding APY exceeds this floor",
    },
    {
        "key": "exit_funding_pct",
        "label_zh": "负费率退出阈值 (%)",
        "label_en": "Negative Funding Exit (%)",
        "type": "float",
        "min": -30.0,
        "max": -2.0,
        "step": 1.0,
        "default": -15.0,
        "unit": "%",
        "desc_zh": "永续年化资金费率跌破该值时自动平仓退出，避免倒贴费率",
        "desc_en": "Close hedge automatically if perp funding falls below this level",
    },
    {
        "key": "allocation_pct",
        "label_zh": "单币对冲仓位占比 (%)",
        "label_en": "Per-Coin Allocation (%)",
        "type": "float",
        "min": 10.0,
        "max": 45.0,
        "step": 5.0,
        "default": 25.0,
        "unit": "%",
        "desc_zh": "每次建仓使用的账户净值比例（严格 1x 零爆仓杠杆）",
        "desc_en": "Equity fraction deployed per 1x delta-neutral leg",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "原生硬止损 (%)",
        "label_en": "Hard Stop (%)",
        "type": "float",
        "min": 1.0,
        "max": 4.0,
        "step": 0.2,
        "default": 2.0,
        "unit": "%",
        "desc_zh": "极端逼空行情下的交易所底层硬止损距离",
        "desc_en": "Exchange-native hard stop distance against extreme squeezes",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "当 ETH/SOL 质押收益叠加永续正向资金费率达到设定年化且风控绿灯时，建立 1x 空单吃息。",
        "stop_loss": "开仓即挂 2.0% 交易所原生硬止损；若资金费率深度转负或单日回撤触发红线则立刻平仓。",
        "profit_lock": "浮盈达到 +0.8% 自动把止损推进至保本位，稳步锁定套息收益。",
    },
    "en": {
        "entry": "Opens a 1x perp short on ETH/SOL when staking + positive funding APY clears threshold under green risk light.",
        "stop_loss": "Attaches native 2.0% hard stop immediately; exits if funding turns deeply negative or daily drawdown caps hit.",
        "profit_lock": "Ratchets stop to breakeven once unrealized PnL reaches +0.8%.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    if not math.isfinite(val):
        return default
    return max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []

    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 100.0:
        return intents
    if ctx.account.daily_drawdown_pct <= -4.5:
        return intents

    min_apy = _param(ctx, "min_combined_apy_pct", 8.0, 4.0, 30.0)
    exit_funding = _param(ctx, "exit_funding_pct", -15.0, -30.0, -2.0)
    alloc_ratio = _param(ctx, "allocation_pct", 25.0, 10.0, 45.0) / 100.0
    hard_stop = _param(ctx, "hard_stop_pct", 2.0, 1.0, 4.0)

    for coin in ("ETH", "SOL"):
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue
        if not math.isfinite(perp.funding_ann_pct):
            continue

        combined_apy = LST_BASE_STAKING_APY[coin] + perp.funding_ann_pct
        sensum = ctx.sensum(coin)
        pos = ctx.position(coin)

        if pos is not None:
            if pos.side == "SHORT" and (combined_apy < 1.0 or perp.funding_ann_pct <= exit_funding):
                intents.append(
                    ctx.intent.close_perp(
                        coin,
                        pct=1.0,
                        reason=f"unified_dual_yield_exit_apy_{combined_apy:.1f}pct",
                    )
                )
            elif pos.unrealized_pnl_pct >= 0.8:
                intents.append(
                    ctx.intent.tighten_stop(
                        coin,
                        mode="BREAKEVEN",
                        reason="unified_dual_yield_ratchet_lock",
                    )
                )
            continue

        if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK", "DEFENSIVE_DELEVERAGE"):
            continue
        if sensum.is_red or combined_apy < min_apy:
            continue

        target_notional = min(max(ctx.account.equity_usd * alloc_ratio, 50.0), 50_000.0)
        if len(ctx.positions) < 2:
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side="SHORT",
                    notional_usd=round(target_notional, 2),
                    max_leverage=1.0,
                    hard_stop_pct=hard_stop,
                    reason=f"unified_wbeth_bnsol_1x_dual_yield_{combined_apy:.1f}pct",
                )
            )
            break

    return intents
