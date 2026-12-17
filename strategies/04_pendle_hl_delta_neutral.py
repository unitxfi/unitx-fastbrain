"""Strategy 04: Pendle / DeFi Yield × Hyperliquid 1x Short Delta-Neutral Net Alpha Harvester.

Continuously computes true risk-adjusted net APY = DeFi yield + HL short funding - tail drag - gas.
Opens/maintains 1x short hedge when net APY clears threshold, and exits cleanly when compressed.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext, calc_defi_perp_net_apy

PARAMS_SCHEMA = [
    {
        "key": "min_net_apy_pct",
        "label_zh": "最低净年化开仓线 (%)",
        "label_en": "Min Risk-Adjusted Net APY (%)",
        "type": "float",
        "min": 5.0,
        "max": 35.0,
        "step": 1.0,
        "default": 12.0,
        "unit": "%",
        "desc_zh": "扣除尾险损耗与再平衡 Gas 后的真实净年化达到此值才开空单对冲",
        "desc_en": "Enter 1x short hedge only when net APY after tail drag & gas beats this hurdle",
    },
    {
        "key": "exit_net_apy_pct",
        "label_zh": "利差压缩退出线 (%)",
        "label_en": "Compression Exit Net APY (%)",
        "type": "float",
        "min": -5.0,
        "max": 6.0,
        "step": 0.5,
        "default": 2.0,
        "unit": "%",
        "desc_zh": "真实净年化跌破此值时自动平掉空单对冲，释放保证金",
        "desc_en": "Close perp short hedge when net APY compresses below this floor",
    },
    {
        "key": "tail_drag_weight",
        "label_zh": "尾险扣减权重",
        "label_en": "Tail-Drag Haircut Multiplier",
        "type": "float",
        "min": 0.1,
        "max": 0.8,
        "step": 0.05,
        "default": 0.35,
        "unit": "x",
        "desc_zh": "按 Phi-GDI P05 极端风险扣除年化安全边际的保守系数",
        "desc_en": "Conservative multiplier converting P05 tail risk into annualized drag",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "实时核算 Pendle/DeFi 收益叠加空单资金费率并扣除尾险与 Gas，净年化达标且绿灯时建 1x 空单对冲。",
        "stop_loss": "挂 2.0% 交易所原生硬止损，防止极端单边逼空击穿对冲腿。",
        "profit_lock": "当市场资金费率倒挂导致真实净年化低于 2% 时，自动平仓退出保住已赚利差。",
    },
    "en": {
        "entry": "Computes DeFi yield + perp funding minus tail drag & gas; hedges 1x short when net APY beats threshold.",
        "stop_loss": "Protects the short hedge leg with a native 2.0% hard stop against violent squeezes.",
        "profit_lock": "Unwinds cleanly whenever funding flips compress true net APY below 2.0%.",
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

    min_net_apy = _param(ctx, "min_net_apy_pct", 12.0, 5.0, 35.0)
    exit_net_apy = _param(ctx, "exit_net_apy_pct", 2.0, -5.0, 6.0)
    drag_w = _param(ctx, "tail_drag_weight", 0.35, 0.1, 0.8)

    pendle = ctx.defi("WETH", protocol="pendle", chain="arbitrum")
    eth = ctx.perp("ETH")
    if pendle is None or eth is None or not pendle.data_fresh:
        return intents
    if not (math.isfinite(pendle.supply_apy_pct) and math.isfinite(eth.funding_ann_pct)):
        return intents

    risk = ctx.tail_risk("ETH")
    p05 = risk.p05_pct if math.isfinite(risk.p05_pct) else -6.0
    tail_drag = max(0.0, abs(p05) * drag_w)
    net_apy = calc_defi_perp_net_apy(
        defi_apy_pct=pendle.supply_apy_pct,
        hl_funding_ann_pct=eth.funding_ann_pct,
        p05_tail_drag_pct=tail_drag,
        rebalance_gas_usd=0.35,
        notional_usd=max(1000.0, ctx.account.equity_usd),
        hold_days=30.0,
    )
    ctx.state["last_net_apy_pct"] = net_apy

    pos = ctx.position("ETH")
    if pos is None and net_apy >= min_net_apy and not ctx.sensum("ETH").is_red:
        intents.append(
            ctx.intent.open_perp(
                coin="ETH",
                side="SHORT",
                notional_usd=round(min(150.0, ctx.account.equity_usd * 0.25), 2),
                max_leverage=1.5,
                hard_stop_pct=2.0,
                reason=f"delta_neutral_net_apy_{net_apy:.1f}pct",
            )
        )
    elif pos is not None and net_apy < exit_net_apy:
        intents.append(ctx.intent.close_perp("ETH", pct=1.0, reason=f"net_apy_compressed_{net_apy:.1f}pct"))
    return intents
