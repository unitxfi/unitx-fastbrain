"""Strategy 03: Stablecoin Idle-Yield Router & Aave/Morpho Depeg Evacuator.

Dual-purpose blue-chip DeFi treasury manager:
  1. Rotates idle USDC/WETH liquidity across whitelisted Aave V3 / Morpho pools when supply APY
     spread pays back gas within breakeven_days_max (using calc_breakeven_days).
  2. Fires instant DEFI_ESCAPE + 1x perp short hedge when borrow APY spikes, health factor drops,
     or stablecoin peg deviates beyond threshold (SVB-style crisis protection).
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext, calc_breakeven_days

PARAMS_SCHEMA = [
    {
        "key": "max_borrow_apy_pct",
        "label_zh": "借贷利率警报线 (%)",
        "label_en": "Max Borrow APY Alert (%)",
        "type": "float",
        "min": 15.0,
        "max": 80.0,
        "step": 5.0,
        "default": 30.0,
        "unit": "%",
        "desc_zh": "池子借贷年化飙升超过此值时判定流动性枯竭并触发撤离",
        "desc_en": "Trigger DeFi escape when borrow APY surges past this liquidity-crunch line",
    },
    {
        "key": "min_health_factor",
        "label_zh": "最低健康因子红线",
        "label_en": "Min Health Factor",
        "type": "float",
        "min": 1.15,
        "max": 2.0,
        "step": 0.05,
        "default": 1.35,
        "unit": "HF",
        "desc_zh": "借贷健康因子跌破此值时立刻撤离并建立 1x 对冲",
        "desc_en": "Evacuate and hedge if lending health factor drops below this floor",
    },
    {
        "key": "max_depeg_bps",
        "label_zh": "稳定币脱锚容忍上限 (bps)",
        "label_en": "Max Stablecoin Depeg (bps)",
        "type": "int",
        "min": 30,
        "max": 300,
        "step": 10,
        "default": 80,
        "unit": "bps",
        "desc_zh": "USDC 等稳定币偏离 1 美元超过该基点时自动避险撤离",
        "desc_en": "Escape immediately when stablecoin peg deviates beyond this basis-point bound",
    },
    {
        "key": "min_rotate_spread_pct",
        "label_zh": "跨池轮动最小利差 (%)",
        "label_en": "Min Pool Rotate Spread (%)",
        "type": "float",
        "min": 1.0,
        "max": 8.0,
        "step": 0.5,
        "default": 2.5,
        "unit": "%",
        "desc_zh": "Aave 与 Morpho 存款利差超过此值且回本天数达标才自动切换",
        "desc_en": "Rotate idle USDC between Aave and Morpho only when APY spread beats this hurdle",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "平时将闲置稳定币在白名单 Aave/Morpho 之间按净利差自动轮动吃息。",
        "stop_loss": "一旦监测到借贷利率飙升、健康因子逼近红线或 USDC 脱锚，1 秒触发链上撤离并挂 1x 永续对冲。",
        "profit_lock": "轮动前严格用回本天数公式核算 Gas 成本，避免无效频繁切换磨损收益。",
    },
    "en": {
        "entry": "Rotates idle stablecoins between whitelisted Aave V3 and Morpho pools when net APY spread pays back gas.",
        "stop_loss": "Fires immediate DEFI_ESCAPE plus 1x ETH perp hedge upon borrow spike, low health factor, or USDC depeg.",
        "profit_lock": "Enforces gas-breakeven gating so treasury yield is never churned by micro-rotations.",
    },
}


def _param(ctx: UnitXContext, key: str, default: float, lo: float, hi: float) -> float:
    raw = ctx.state.get("params", {}) if isinstance(ctx.state.get("params"), dict) else {}
    val = float(raw.get(key, default))
    return default if not math.isfinite(val) else max(lo, min(hi, val))


def on_tick(ctx: UnitXContext) -> list[Intent]:
    intents: list[Intent] = []
    if not math.isfinite(ctx.account.equity_usd) or ctx.account.equity_usd < 50.0:
        return intents

    max_borrow = _param(ctx, "max_borrow_apy_pct", 30.0, 15.0, 80.0)
    min_hf = _param(ctx, "min_health_factor", 1.35, 1.15, 2.0)
    max_depeg = _param(ctx, "max_depeg_bps", 80.0, 30.0, 300.0)
    min_rotate_spread = _param(ctx, "min_rotate_spread_pct", 2.5, 1.0, 8.0)

    aave = ctx.defi("USDC", protocol="aave-v3")
    morpho = ctx.defi("USDC", protocol="morpho")
    pool = aave or morpho
    if pool is None or not pool.data_fresh:
        return intents

    intel_eth = ctx.sensum("ETH")
    borrow_spike = (math.isfinite(pool.borrow_apy_pct) and pool.borrow_apy_pct >= max_borrow) or (
        math.isfinite(pool.utilization_pct) and pool.utilization_pct >= 95.0
    )
    health_danger = math.isfinite(pool.health_factor) and pool.health_factor <= min_hf
    depeg_alert = math.isfinite(pool.peg_deviation_bps) and abs(pool.peg_deviation_bps) >= max_depeg

    if borrow_spike or health_danger or depeg_alert or intel_eth.is_red:
        if not ctx.state.get("evac_sent"):
            ctx.state["evac_sent"] = True
            intents.append(
                ctx.intent.defi_escape(
                    protocol=pool.protocol,
                    asset=pool.asset,
                    chain=pool.chain,
                    contract_address=pool.contract_address,
                    pct=1.0,
                    hedge_perp_coin="ETH",
                    hedge_notional_usd=min(200.0, ctx.account.equity_usd * 0.25),
                    reason=(
                        f"defi_escape:borrow={pool.borrow_apy_pct:.1f}%,"
                        f"hf={pool.health_factor:.2f},peg={pool.peg_deviation_bps:.0f}bps"
                    ),
                )
            )
            if not ctx.has_position("ETH") and ctx.perp("ETH") is not None:
                intents.append(
                    ctx.intent.open_perp(
                        coin="ETH",
                        side="SHORT",
                        notional_usd=round(min(150.0, ctx.account.equity_usd * 0.20), 2),
                        max_leverage=1.5,
                        hard_stop_pct=1.8,
                        reason="instant_1x_delta_hedge_during_defi_escape",
                    )
                )
        return intents

    # Healthy market: evaluate gas-justified idle yield rotation between Aave V3 & Morpho
    if aave is not None and morpho is not None and aave.data_fresh and morpho.data_fresh:
        apy_diff = morpho.supply_apy_pct - aave.supply_apy_pct
        if apy_diff >= min_rotate_spread and not ctx.state.get("rotated_to_morpho"):
            breakeven_d = calc_breakeven_days(
                current_apy_pct=aave.supply_apy_pct,
                target_apy_pct=morpho.supply_apy_pct,
                migration_cost_usd=0.60,
                notional_usd=max(500.0, ctx.account.equity_usd * 0.4),
            )
            if breakeven_d <= 7.0:
                ctx.state["rotated_to_morpho"] = True
                intents.append(
                    ctx.intent.defi_rotate(
                        from_protocol="aave-v3",
                        to_protocol="morpho",
                        asset="USDC",
                        chain=morpho.chain,
                        contract_address=morpho.contract_address,
                        notional_usd=round(ctx.account.equity_usd * 0.4, 2),
                        reason=f"idle_usdc_rotate_spread_{apy_diff:.1f}pct_be_{breakeven_d:.1f}d",
                    )
                )
    return intents
