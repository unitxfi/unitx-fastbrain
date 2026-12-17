"""Strategy 07: Cross-Venue Basis & Dislocation Mean-Reversion Arbitrage.

Compares live perp mark price against an external spot/index reference supplied in
`ctx.custom_signals["venue_ref"]` (or an internal slow median anchor when running standalone).
Only fades basis dislocations wide enough to beat 15bps round-trip friction plus spread.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

ARB_COINS = ("BTC", "ETH", "SOL")

PARAMS_SCHEMA = [
    {
        "key": "entry_basis_bps",
        "label_zh": "触发价差偏离阈值 (bps)",
        "label_en": "Entry Basis Dislocation (bps)",
        "type": "float",
        "min": 25.0,
        "max": 120.0,
        "step": 5.0,
        "default": 45.0,
        "unit": "bps",
        "desc_zh": "跨所或期现基差偏离必须显著超过 15bps 真实摩擦才反向回归入场",
        "desc_en": "Minimum basis dislocation (well above 15bps friction) required to fade",
    },
    {
        "key": "exit_basis_bps",
        "label_zh": "价差收敛平仓线 (bps)",
        "label_en": "Basis Convergence Exit (bps)",
        "type": "float",
        "min": 2.0,
        "max": 25.0,
        "step": 1.0,
        "default": 8.0,
        "unit": "bps",
        "desc_zh": "价差回归到此基点以内时自动止盈离场",
        "desc_en": "Take profit once basis mean-reverts inside this band",
    },
    {
        "key": "cooldown_mins",
        "label_zh": "防刷佣冷却间隔 (分钟)",
        "label_en": "Anti-Churn Cooldown (mins)",
        "type": "int",
        "min": 10,
        "max": 90,
        "step": 5,
        "default": 25,
        "unit": "m",
        "desc_zh": "两次套利建仓的最小时间间隔，严守反刷佣红线",
        "desc_en": "Minimum cooldown between basis entries to prevent fee-churn",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "当主流币永续价格相对现货/跨所参考价偏离超过 45bps（扣除 15bps 摩擦仍有正期望）且绿灯时，反向套利入场。",
        "stop_loss": "开仓即锁 1.5% 原生硬止损，若价差因极端单边继续走阔绝不硬扛。",
        "profit_lock": "价差收敛至 8bps 以内自动平仓落袋，浮盈达 +0.5% 即收紧至保本位。",
    },
    "en": {
        "entry": "Fades perp-vs-reference basis dislocations above 45bps (net of 15bps friction) under green risk light.",
        "stop_loss": "Enforces a tight 1.5% native hard stop so regime breaks never blow up mean-reversion legs.",
        "profit_lock": "Takes profit once basis converges within 8bps and snaps stops to breakeven at +0.5% PnL.",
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

    entry_bps = _param(ctx, "entry_basis_bps", 45.0, 25.0, 120.0)
    exit_bps = _param(ctx, "exit_basis_bps", 8.0, 2.0, 25.0)
    cooldown_ms = int(_param(ctx, "cooldown_mins", 25.0, 10.0, 90.0)) * 60 * 1000
    venue_refs = ctx.custom_signals.get("venue_ref", {}) if isinstance(ctx.custom_signals, dict) else {}

    for coin in ARB_COINS:
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.mark_px) or perp.mark_px <= 0.0:
            continue

        # Update slow rolling anchor in state for standalone operation
        anchor_key = f"basis_ema:{coin}"
        prev_ema = float(ctx.state.get(anchor_key, perp.mark_px))
        if not math.isfinite(prev_ema) or prev_ema <= 0.0:
            prev_ema = perp.mark_px
        ema_px = prev_ema * 0.85 + perp.mark_px * 0.15
        ctx.state[anchor_key] = ema_px

        ext_ref = venue_refs.get(coin) if isinstance(venue_refs, dict) else None
        ref_px = float(ext_ref) if (isinstance(ext_ref, (int, float)) and math.isfinite(ext_ref) and ext_ref > 0) else ema_px
        basis_bps = ((perp.mark_px - ref_px) / ref_px) * 10_000.0
        spread_guard = perp.spread_bps if math.isfinite(perp.spread_bps) else 2.0

        pos = ctx.position(coin)
        if pos is not None:
            if abs(basis_bps) <= exit_bps:
                intents.append(ctx.intent.close_perp(coin, pct=1.0, reason=f"basis_converged_{basis_bps:+.1f}bps"))
            elif pos.unrealized_pnl_pct >= 0.5:
                intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="basis_ratchet_lock"))
            continue

        if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            continue
        if ctx.sensum(coin).is_red or spread_guard > 8.0:
            continue
        if ctx.ts_ms - int(ctx.state.get(f"last_arb:{coin}", 0)) < cooldown_ms:
            continue

        # Only fade genuine dislocations well above 15bps round-trip friction
        if abs(basis_bps) >= max(entry_bps, 20.0 + spread_guard * 2.0) and abs(perp.change_5m_pct) < 2.8:
            side = "SHORT" if basis_bps > 0 else "LONG"
            ctx.state[f"last_arb:{coin}"] = ctx.ts_ms
            intents.append(
                ctx.intent.open_perp(
                    coin=coin,
                    side=side,
                    notional_usd=round(min(140.0, ctx.account.equity_usd * 0.20), 2),
                    max_leverage=1.5,
                    hard_stop_pct=1.5,
                    reason=f"basis_fade_{basis_bps:+.1f}bps",
                )
            )
    return intents
