"""Strategy 02: 15m Sharp-Dip Sniper + Sensum Red-Light Gate + Rapid Breakeven Ratchet.

Offensive spear verified on 1-minute live replay: enters liquid majors on sharp 15m wicks
only when Sensum != RED and tail skew is controlled, relying on the outer Trusted Shell
for immediate native L1 hard stop and monotonic breakeven profit lock.
"""
from __future__ import annotations

import math
from unitx_sdk import Intent, UnitXContext

TARGET_COINS = ("BTC", "ETH", "SOL", "HYPE")

PARAMS_SCHEMA = [
    {
        "key": "dip_threshold_15m_pct",
        "label_zh": "15分钟急跌接针幅度 (%)",
        "label_en": "15m Sharp-Dip Threshold (%)",
        "type": "float",
        "min": -3.0,
        "max": -0.4,
        "step": 0.1,
        "default": -0.7,
        "unit": "%",
        "desc_zh": "主流币 15 分钟内急跌超过该幅度且无黑天鹅红灯时触发接针做多",
        "desc_en": "Minimum 15-minute drop required to snipe a rebound on liquid majors",
    },
    {
        "key": "max_leverage",
        "label_zh": "最高杠杆上限 (x)",
        "label_en": "Max Leverage (x)",
        "type": "float",
        "min": 1.0,
        "max": 3.0,
        "step": 0.5,
        "default": 2.0,
        "unit": "x",
        "desc_zh": "单笔接针开仓允许使用的最高杠杆倍数",
        "desc_en": "Maximum leverage permitted per dip-snipe entry",
    },
    {
        "key": "hard_stop_pct",
        "label_zh": "L1 原生硬止损 (%)",
        "label_en": "Native L1 Hard Stop (%)",
        "type": "float",
        "min": 0.8,
        "max": 3.5,
        "step": 0.1,
        "default": 1.8,
        "unit": "%",
        "desc_zh": "成交瞬间自动挂在交易所底层的不可撤硬止损距离",
        "desc_en": "Atomic exchange-native hard stop attached on fill",
    },
    {
        "key": "cooldown_mins",
        "label_zh": "同币冷却时间 (分钟)",
        "label_en": "Per-Coin Cooldown (mins)",
        "type": "int",
        "min": 10,
        "max": 120,
        "step": 5,
        "default": 30,
        "unit": "m",
        "desc_zh": "防止单边阴跌中连续频繁接飞刀的最小冷却间隔",
        "desc_en": "Minimum cooldown between entries on the same coin to prevent knife-catching",
    },
]

BEHAVIOR_SUMMARY = {
    "zh": {
        "entry": "仅在 BTC/ETH/SOL/HYPE 15 分钟急跌插针且 Sensum 非红灯、尾险可控时小仓位低吸。",
        "stop_loss": "开仓即锁 1.8% 交易所 L1 原生硬止损，同币 30 分钟冷却防连环接飞刀。",
        "profit_lock": "反弹盈利后自动激活保本棘轮，若遇突发红灯立即把盈利仓止损推至成本线。",
    },
    "en": {
        "entry": "Snipes liquid major 15m washout dips only when Sensum is not RED and tail risk is bounded.",
        "stop_loss": "Enforces immediate 1.8% native L1 hard stop plus 30-minute per-coin anti-knife cooldown.",
        "profit_lock": "Locks rebound profits via monotonic breakeven ratchet and tightens instantly on RED alerts.",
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

    dip_thresh = _param(ctx, "dip_threshold_15m_pct", -0.70, -3.0, -0.4)
    max_lev = _param(ctx, "max_leverage", 2.0, 1.0, 3.0)
    hard_stop = _param(ctx, "hard_stop_pct", 1.8, 0.8, 3.5)
    cooldown_ms = int(_param(ctx, "cooldown_mins", 30.0, 10.0, 120.0)) * 60 * 1000

    for coin, pos in ctx.positions.items():
        intel = ctx.sensum(coin)
        if intel.is_red and math.isfinite(pos.unrealized_pnl_pct) and pos.unrealized_pnl_pct >= 0.25:
            intents.append(ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="sensum_red_lock"))

    if ctx.brain.action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
        return intents

    for coin in TARGET_COINS:
        if ctx.has_position(coin):
            continue
        perp = ctx.perp(coin)
        if perp is None or not math.isfinite(perp.change_15m_pct) or not math.isfinite(perp.mark_px) or perp.mark_px <= 0:
            continue
        intel = ctx.sensum(coin)
        risk = ctx.tail_risk(coin)
        if intel.is_red or (math.isfinite(risk.p05_pct) and risk.p05_pct <= -10.0):
            continue

        last_entry_ms = int(ctx.state.get(f"last_entry:{coin}", 0))
        if ctx.ts_ms - last_entry_ms < cooldown_ms:
            continue

        if perp.change_15m_pct <= dip_thresh:
            size_usd = min(120.0, ctx.account.equity_usd * 0.25)
            if size_usd >= 15.0:
                ctx.state[f"last_entry:{coin}"] = ctx.ts_ms
                intents.append(
                    ctx.intent.open_perp(
                        coin=coin,
                        side="LONG",
                        notional_usd=round(size_usd, 2),
                        max_leverage=min(max_lev, ctx.brain.target_max_leverage),
                        hard_stop_pct=hard_stop,
                        reason=f"15m_dip_{perp.change_15m_pct:.2f}pct",
                    )
                )
    return intents
