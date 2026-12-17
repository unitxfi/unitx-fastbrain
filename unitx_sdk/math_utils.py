"""Pure deterministic cross-market math utilities for UnitX strategies."""
from __future__ import annotations


def calc_defi_perp_net_apy(
    defi_apy_pct: float,
    hl_funding_ann_pct: float,
    p05_tail_drag_pct: float = 0.0,
    rebalance_gas_usd: float = 0.25,
    notional_usd: float = 10_000.0,
    hold_days: float = 30.0,
) -> float:
    """Compute risk-adjusted net APY across DeFi yield + 1x Hyperliquid short funding hedge.

    Positive `hl_funding_ann_pct` means longs pay shorts, so a 1x short hedge EARNS funding.
    `p05_tail_drag_pct` is subtracted as annualized depeg / basis tail haircut.
    """
    notional = max(100.0, float(notional_usd))
    days = max(1.0, float(hold_days))
    annualized_gas_pct = (max(0.0, float(rebalance_gas_usd)) / notional) * (365.0 / days) * 100.0
    net = float(defi_apy_pct) + float(hl_funding_ann_pct) - abs(float(p05_tail_drag_pct)) - annualized_gas_pct
    return round(net, 4)


def calc_breakeven_days(
    current_apy_pct: float,
    target_apy_pct: float,
    migration_cost_usd: float,
    notional_usd: float,
) -> float:
    """Days required for a DeFi yield spread to pay back gas + slippage migration cost."""
    spread_pct = float(target_apy_pct) - float(current_apy_pct)
    if spread_pct <= 0.0 or notional_usd <= 0.0:
        return float("inf")
    daily_gain_usd = float(notional_usd) * (spread_pct / 100.0) / 365.0
    if daily_gain_usd <= 1e-9:
        return float("inf")
    return round(max(0.0, float(migration_cost_usd)) / daily_gain_usd, 2)
