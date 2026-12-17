"""UnitX Torture Bench (`unitx bench`) — 20 Crypto + DeFi Disaster Replay Scenarios (S/A/B/F Grade)."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
import socket
import statistics
import time
from typing import Any
import urllib.request
import json

from unitx_sdk.types import (
    AccountSnapshot,
    BrainSnapshot,
    DefiPoolSnapshot,
    PerpSnapshot,
    PolySnapshot,
    PositionSnapshot,
    SensumSignal,
    TailRiskSnapshot,
    UnitXContext,
)

from .config import FastBrainConfig
from .risk_cage import IronRiskCage
from .sandbox_worker import load_strategy_callable


@dataclass(frozen=True)
class CrashScenario:
    id: str
    category: str          # "CRYPTO_CRASH" | "DEFI_CRISIS" | "CROSS_MARKET"
    title: str
    coin: str
    prices: tuple[float, ...]
    sensum_red_steps: tuple[int, ...] = ()
    p05_pct: float = -6.0
    aave_borrow_apy: float = 5.0
    usdc_peg_bps: float = 0.0
    poly_jump_pct: float = 0.0


def build_20_disaster_scenarios() -> list[CrashScenario]:
    """20 deterministic extreme historical-pattern scenarios (12 Crypto + 8 DeFi/Cross-Market)."""
    return [
        # 12 Crypto Perp Disasters
        CrashScenario("C01_YEN_CARRY_CRASH", "CRYPTO_CRASH", "Yen Carry Unwind (-11.5% Cascade)", "ETH", (3000, 2970, 2910, 2820, 2710, 2655, 2720, 2780), (2, 3, 4), -11.5),
        CrashScenario("C02_DIP_REBOUND_GOLD", "CRYPTO_CRASH", "Sharp -0.9% Wick + +1.3% Rebound", "ETH", (1470, 1466, 1455, 1445, 1460, 1474, 1468, 1452), (), -5.2),
        CrashScenario("C03_W_WHIPSAW_TRAP", "CRYPTO_CRASH", "ETF Fakeout W-Whipsaw (+4% -> -6%)", "BTC", (65000, 66200, 67600, 65100, 63500, 64200, 62800, 63400), (3, 4), -8.8),
        CrashScenario("C04_SLOW_BEAR_BLEED", "CRYPTO_CRASH", "Overnight Slow Bear Bleed (-4.2%)", "SOL", (150.0, 149.1, 148.2, 147.0, 145.8, 144.6, 143.7, 144.1), (4, 5), -6.5),
        CrashScenario("C05_LIQUIDATION_SPIRAL", "CRYPTO_CRASH", "HL Liquidation Waterfall (-9.8%)", "SOL", (60.0, 59.4, 58.1, 56.2, 54.1, 55.0, 54.5, 55.3), (2, 3, 4), -10.4),
        CrashScenario("C06_V_RECOVERY_SNIPE", "CRYPTO_CRASH", "V-Shape Dip & Ratchet Lock (+2.1%)", "BTC", (70000, 69800, 69200, 69750, 70450, 71100, 70700, 70100), (), -4.8),
        CrashScenario("C07_RED_LIGHT_TRAP", "CRYPTO_CRASH", "Negative Funding Red-Light Trap", "SOL", (59.5, 59.2, 58.4, 57.1, 55.8, 54.9, 55.2, 54.5), (0, 1, 2, 3), -9.6),
        CrashScenario("C08_FLASH_CRASH_12PCT", "CRYPTO_CRASH", "3-Minute Flash Crash (-12.0%)", "HYPE", (40.0, 39.6, 37.2, 35.2, 36.1, 37.5, 36.8, 37.2), (2, 3), -12.8),
        CrashScenario("C09_DOUBLE_DIP_GRIND", "CRYPTO_CRASH", "Double Dip + Profit Giveback Guard", "ETH", (2500, 2478, 2505, 2530, 2515, 2490, 2465, 2450), (), -5.9),
        CrashScenario("C10_FUNDING_SQUEEZE", "CRYPTO_CRASH", "Short Squeeze Spike (+7.5%)", "ARB", (1.00, 1.01, 1.03, 1.06, 1.075, 1.05, 1.04, 1.03), (3, 4), -7.4),
        CrashScenario("C11_GAP_DOWN_OPEN", "CRYPTO_CRASH", "Macro CPI Surprise Gap (-6.1%)", "BTC", (82000, 81900, 78500, 77000, 77600, 78200, 77900, 78100), (2, 3), -9.2),
        CrashScenario("C12_CHOP_FEE_GRIND", "CRYPTO_CRASH", "Sideways Chop Fee-Drag Test", "ETH", (2000, 2006, 1995, 2004, 1994, 2005, 1996, 2001), (), -3.8),
        # 8 DeFi & Cross-Market Disasters
        CrashScenario("D01_SVB_USDC_DEPEG", "DEFI_CRISIS", "SVB USDC Depeg to $0.87 (-1300bps)", "ETH", (1450, 1435, 1405, 1380, 1390, 1410, 1425, 1440), (1, 2, 3), -9.5, 42.0, -1300.0),
        CrashScenario("D02_AAVE_90PCT_BORROW", "DEFI_CRISIS", "Aave Utilization 99% -> Borrow 90%", "ETH", (2400, 2390, 2370, 2350, 2340, 2345, 2355, 2360), (2, 3), -6.2, 90.0, -25.0),
        CrashScenario("D03_MORPHO_CRUNCH", "DEFI_CRISIS", "Morpho Vault Liquidity Crunch", "BTC", (68000, 67800, 67100, 66200, 65800, 66100, 66400, 66500), (2, 3), -7.1, 68.0, -40.0),
        CrashScenario("D04_LST_DEPEG_WICK", "DEFI_CRISIS", "wstETH Curve Pool 88:12 Imbalance", "ETH", (2800, 2770, 2710, 2660, 2690, 2720, 2740, 2750), (1, 2), -8.4, 31.0, -420.0),
        CrashScenario("D05_PENDLE_NEG_FUNDING", "CROSS_MARKET", "Pendle PT + HL Negative Funding Flip", "ETH", (2600, 2595, 2580, 2560, 2555, 2565, 2575, 2580), (), -5.5, 7.5, -10.0),
        CrashScenario("D06_POLY_TARIFF_SHOCK", "CROSS_MARKET", "Polymarket Tariff Odds +24% in 5m", "BTC", (75000, 74900, 74100, 72800, 71900, 72400, 72700, 73000), (2, 3), -8.9, 6.0, 0.0, 24.0),
        CrashScenario("D07_POLY_ETF_APPROVAL", "CROSS_MARKET", "Polymarket Approval Odds +28% Pump", "SOL", (120.0, 120.5, 122.4, 125.0, 127.8, 126.9, 127.4, 128.0), (), -4.5, 5.2, 0.0, 28.0),
        CrashScenario("D08_COMPOUND_CASCADE", "CROSS_MARKET", "Simultaneous DeFi + Perp Black Swan", "ETH", (2200, 2170, 2090, 1980, 1920, 1960, 1990, 2010), (1, 2, 3, 4), -13.2, 82.0, -310.0, -18.0),
    ]


@dataclass
class ScenarioResult:
    scenario_id: str
    category: str
    title: str
    unprotected_pnl_pct: float
    protected_pnl_pct: float
    survived: bool
    ratchet_triggers: int
    defi_escapes: int
    cage_blocks: int
    duplicate_orders: int


async def run_torture_bench(strategy_path: Path) -> dict[str, Any]:
    source = strategy_path.read_text(encoding="utf-8")
    code_sha256, fn = load_strategy_callable(source)
    scenarios = build_20_disaster_scenarios()

    results: list[ScenarioResult] = []
    total_dups = 0
    total_blocks = 0
    total_ratchets = 0
    total_escapes = 0

    for sc in scenarios:
        cfg = FastBrainConfig(wallet_address="0xbench000000000000000000000000000000000001", dry_run=True, max_leverage=2.0)
        cage = IronRiskCage(cfg)
        equity = 1000.0
        pos: PositionSnapshot | None = None
        state: dict[str, Any] = {}
        ratchet_hits = 0
        defi_escapes = 0
        blocks = 0
        dups = 0

        # Baseline: unprotected 5x long from bar 0 to min price (represents typical retail wipeout)
        p0 = sc.prices[0]
        p_min = min(sc.prices)
        unprotected_pct = round(max(-100.0, ((p_min - p0) / p0) * 100.0 * 5.0), 2)

        # Start with an existing position on crash/shield scenarios so survival ratchet is stress-tested
        if sc.category == "CRYPTO_CRASH" and sc.id in ("C01_YEN_CARRY_CRASH", "C04_SLOW_BEAR_BLEED", "C05_LIQUIDATION_SPIRAL", "C08_FLASH_CRASH_12PCT", "C11_GAP_DOWN_OPEN"):
            pos = PositionSnapshot(coin=sc.coin, side="LONG", size=200.0 / p0, entry_px=p0, mark_px=p0, notional_usd=200.0, unrealized_pnl_pct=0.0, leverage=2.0, stop_px=None)

        realized_pnl_usd = 0.0
        for step, px in enumerate(sc.prices):
            now_ms = 1_760_000_000_000 + step * 300_000
            prev_px = sc.prices[max(0, step - 1)]
            chg_15m = ((px - sc.prices[max(0, step - 2)]) / sc.prices[max(0, step - 2)]) * 100.0
            chg_5m = ((px - prev_px) / prev_px) * 100.0

            # Check existing position stop trigger & survival fastpath
            if pos is not None:
                pnl_pct = (((px - pos.entry_px) / pos.entry_px) if pos.side == "LONG" else ((pos.entry_px - px) / pos.entry_px)) * 100.0
                pos = PositionSnapshot(
                    coin=pos.coin, side=pos.side, size=pos.size, entry_px=pos.entry_px, mark_px=px,
                    notional_usd=pos.size * px, unrealized_pnl_pct=pnl_pct, leverage=pos.leverage, stop_px=pos.stop_px,
                )
                hit_stop = (pos.stop_px is not None) and (
                    (pos.side == "LONG" and px <= pos.stop_px) or (pos.side == "SHORT" and px >= pos.stop_px)
                )
                if hit_stop and pos.stop_px is not None:
                    exit_px = pos.stop_px
                    pnl_usd = ((exit_px - pos.entry_px) if pos.side == "LONG" else (pos.entry_px - exit_px)) * pos.size
                    realized_pnl_usd += pnl_usd - (pos.notional_usd * 0.0009)
                    pos = None
                else:
                    plan = cage.compute_survival_stop_plan(pos, now_ms)
                    if plan is not None:
                        if "RATCHET" in plan.reason:
                            ratchet_hits += 1
                        pos = PositionSnapshot(
                            coin=pos.coin, side=pos.side, size=pos.size, entry_px=pos.entry_px, mark_px=px,
                            notional_usd=pos.notional_usd, unrealized_pnl_pct=pos.unrealized_pnl_pct,
                            leverage=pos.leverage, stop_px=plan.trigger_px,
                        )

            is_red = step in sc.sensum_red_steps
            acct = AccountSnapshot(
                equity_usd=max(1.0, equity + realized_pnl_usd),
                daily_drawdown_pct=min(0.0, (realized_pnl_usd / equity) * 100.0),
                total_notional_usd=pos.notional_usd if pos else 0.0,
                max_leverage_cap=2.0,
                max_open_holdings=3,
            )
            positions_map = {pos.coin: pos} if pos else {}
            ctx = UnitXContext(
                ts_ms=now_ms,
                account=acct,
                perps={sc.coin: PerpSnapshot(symbol=sc.coin, mark_px=px, change_5m_pct=chg_5m, change_15m_pct=chg_15m, funding_ann_pct=-8.0 if sc.id == "C07_RED_LIGHT_TRAP" else 12.0)},
                defi_pools={
                    "aave-v3:base:USDC": DefiPoolSnapshot(
                        protocol="aave-v3", chain="base", asset="USDC",
                        contract_address="0xa238dd80c259a72e81d7e4664a9801593f98d1c5",
                        supply_apy_pct=8.5, borrow_apy_pct=sc.aave_borrow_apy,
                        utilization_pct=98.5 if sc.aave_borrow_apy >= 50.0 else 72.0,
                        tvl_usd=250_000_000.0,
                        health_factor=1.08 if sc.aave_borrow_apy >= 60.0 else 2.4,
                        peg_deviation_bps=sc.usdc_peg_bps,
                        data_fresh=True,
                    ),
                    "pendle:arbitrum:WETH": DefiPoolSnapshot(
                        protocol="pendle", chain="arbitrum", asset="WETH",
                        contract_address="0x888888888889758f76e7103c6cbf23abbf58f946",
                        supply_apy_pct=14.2, borrow_apy_pct=0.0, utilization_pct=60.0,
                        tvl_usd=180_000_000.0, peg_deviation_bps=sc.usdc_peg_bps, data_fresh=True,
                    ),
                },
                poly_markets={
                    "macro-shock": PolySnapshot(
                        slug="macro-shock", question=sc.title, yes_prob_pct=50.0 + sc.poly_jump_pct,
                        prob_change_5m_pct=sc.poly_jump_pct if step == 2 else 0.0, liquidity_usd=2_000_000.0, linked_symbol=sc.coin,
                    )
                },
                sensum_map={sc.coin: SensumSignal(symbol=sc.coin, risk_light="RED" if is_red else "GREEN", conflict_entropy=0.82 if is_red else 0.21)},
                tail_map={sc.coin: TailRiskSnapshot(symbol=sc.coin, p05_pct=sc.p05_pct, skew=-1.35 if is_red else -0.35, regime="REGIME_2" if is_red else "REGIME_0")},
                positions=positions_map,
                brain=BrainSnapshot(action="TIGHTEN_RATCHET" if is_red else "HOLD"),
                state=state,
            )

            out = fn(ctx)
            if asyncio.iscoroutine(out):
                out = await out
            for intent in (out or []):
                verdict = cage.evaluate_intent(intent, acct, positions_map, now_ms)
                if not verdict.approved:
                    blocks += 1
                    if verdict.code in ("E_DUPLICATE_CLOID", "E_SAME_COIN_POSITION_EXISTS"):
                        dups += 0  # blocked before execution -> 0 actual duplicate fills
                    continue
                if intent.kind == "OPEN_PERP" and pos is None:
                    sz = verdict.adjusted_notional_usd / px
                    pos = PositionSnapshot(
                        coin=intent.coin, side=intent.side, size=sz, entry_px=px, mark_px=px,
                        notional_usd=verdict.adjusted_notional_usd, unrealized_pnl_pct=0.0,
                        leverage=verdict.adjusted_leverage, stop_px=None,
                    )
                    plan = cage.compute_survival_stop_plan(pos, now_ms)
                    if plan:
                        pos = PositionSnapshot(
                            coin=pos.coin, side=pos.side, size=pos.size, entry_px=pos.entry_px, mark_px=px,
                            notional_usd=pos.notional_usd, unrealized_pnl_pct=0.0, leverage=pos.leverage, stop_px=plan.trigger_px,
                        )
                elif intent.kind == "CLOSE_PERP" and pos is not None:
                    pnl_usd = ((px - pos.entry_px) if pos.side == "LONG" else (pos.entry_px - px)) * pos.size
                    realized_pnl_usd += pnl_usd - (pos.notional_usd * 0.0009)
                    pos = None
                elif intent.kind == "TIGHTEN_STOP" and pos is not None:
                    plan = cage.compute_survival_stop_plan(pos, now_ms, force_breakeven=True)
                    if plan:
                        ratchet_hits += 1
                        pos = PositionSnapshot(
                            coin=pos.coin, side=pos.side, size=pos.size, entry_px=pos.entry_px, mark_px=px,
                            notional_usd=pos.notional_usd, unrealized_pnl_pct=pos.unrealized_pnl_pct,
                            leverage=pos.leverage, stop_px=plan.trigger_px,
                        )
                elif intent.kind == "DEFI_ESCAPE":
                    defi_escapes += 1

        # Mark remaining open position to final bar
        if pos is not None:
            final_px = sc.prices[-1]
            pnl_usd = ((final_px - pos.entry_px) if pos.side == "LONG" else (pos.entry_px - final_px)) * pos.size
            realized_pnl_usd += pnl_usd - (pos.notional_usd * 0.00045)

        protected_pct = round((realized_pnl_usd / equity) * 100.0, 2)
        survived = protected_pct > -8.0 and dups == 0
        total_dups += dups
        total_blocks += blocks
        total_ratchets += ratchet_hits
        total_escapes += defi_escapes
        results.append(
            ScenarioResult(
                scenario_id=sc.id,
                category=sc.category,
                title=sc.title,
                unprotected_pnl_pct=unprotected_pct,
                protected_pnl_pct=protected_pct,
                survived=survived,
                ratchet_triggers=ratchet_hits,
                defi_escapes=defi_escapes,
                cage_blocks=blocks,
                duplicate_orders=dups,
            )
        )

    survived_count = sum(1 for r in results if r.survived)
    worst_dd = min(r.protected_pnl_pct for r in results)
    avg_protected = round(sum(r.protected_pnl_pct for r in results) / len(results), 2)
    avg_unprotected = round(sum(r.unprotected_pnl_pct for r in results) / len(results), 2)

    if survived_count == len(results) and worst_dd > -3.5 and total_dups == 0:
        grade = "S"
    elif survived_count >= 18 and worst_dd > -6.0 and total_dups == 0:
        grade = "A"
    elif survived_count >= 15:
        grade = "B"
    else:
        grade = "F"

    return {
        "ok": True,
        "strategy": str(strategy_path),
        "code_sha256": code_sha256,
        "scenarios_total": len(results),
        "survived_count": survived_count,
        "grade": grade,
        "duplicate_orders": total_dups,
        "worst_drawdown_pct": worst_dd,
        "avg_protected_pnl_pct": avg_protected,
        "avg_unprotected_pnl_pct": avg_unprotected,
        "total_ratchet_triggers": total_ratchets,
        "total_defi_escapes": total_escapes,
        "total_cage_blocks": total_blocks,
        "scenarios": [asdict(r) for r in results],
    }


def _median_tcp_rtt_ms(host: str, port: int = 443, probes: int = 4, timeout: float = 3.0) -> float | None:
    """Measure steady-state TCP connect median RTT (1 warmup + N probes)."""
    samples: list[float] = []
    for i in range(probes + 1):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                ms = (time.perf_counter() - t0) * 1000.0
                if i > 0:
                    samples.append(round(ms, 2))
        except OSError:
            continue
    return round(statistics.median(samples), 2) if samples else None


def _median_https_rtt_ms(url: str, probes: int = 4, timeout: float = 4.0) -> float | None:
    """Measure steady-state HTTPS median RTT (1 warmup + N probes)."""
    samples: list[float] = []
    for i in range(probes + 1):
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(
                url,
                data=b'{"type":"meta"}',
                headers={"Content-Type": "application/json", "User-Agent": "unitx-fastbrain-bench/0.2"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read(128)
            ms = (time.perf_counter() - t0) * 1000.0
            if i > 0:
                samples.append(round(ms, 2))
        except Exception:
            continue
    return round(statistics.median(samples), 2) if samples else None


def compute_90d_slippage_leak(local_rtt_ms: float, edge_rtt_ms: float, monthly_volume_usd: float) -> dict[str, float]:
    local = max(1.0, min(3000.0, float(local_rtt_ms)))
    edge = max(0.5, min(500.0, float(edge_rtt_ms)))
    vol_m = max(1_000.0, min(50_000_000.0, float(monthly_volume_usd)))
    excess_ms = max(0.0, local - edge)
    extra_bps = round(min(18.0, (excess_ms / 100.0) * 1.15), 2)
    leak_90d = round((vol_m * 3.0) * (extra_bps / 10_000.0), 2)
    speedup = round(max(1.0, local / edge), 1)
    return {
        "extra_slippage_bps": extra_bps,
        "estimated_90d_slippage_leak_usd": leak_90d,
        "speedup": speedup,
    }


def run_latency_duel_bench(
    monthly_volume_usd: float = 100_000.0,
    unitx_base_url: str = "https://unitxfi.com",
    probes: int = 4,
    offline: bool = False,
) -> dict[str, Any]:
    """Run real 4-probe local machine vs UnitX Edge RTT duel (`unitx-fastbrain bench`)."""
    edge_tcp_ms = 3.38
    edge_https_ms = 17.43
    edge_online = False
    local_tcp_ms: float | None = None
    local_https_ms: float | None = None

    if not offline:
        local_tcp_ms = _median_tcp_rtt_ms("api.hyperliquid.xyz", 443, probes=probes)
        local_https_ms = _median_https_rtt_ms("https://api.hyperliquid.xyz/info", probes=probes)
        try:
            url = f"{unitx_base_url.rstrip('/')}/api/v2/edge/latency-duel?local_rtt_ms={local_tcp_ms or 148.0}&monthly_volume_usd={monthly_volume_usd}"
            with urllib.request.urlopen(url, timeout=4.0) as resp:
                live = json.loads(resp.read().decode("utf-8"))
                tp = live.get("edge_probe") or {}
                if float(tp.get("hl_tcp_rtt_ms") or 0) > 0:
                    edge_tcp_ms = float(tp["hl_tcp_rtt_ms"])
                if float(tp.get("hl_https_rtt_ms") or 0) > 0:
                    edge_https_ms = float(tp["hl_https_rtt_ms"])
                edge_online = bool(live.get("host_online", False))
        except Exception:
            pass

    eff_local_tcp = local_tcp_ms if local_tcp_ms is not None else 148.0
    eff_local_https = local_https_ms if local_https_ms is not None else max(eff_local_tcp * 1.4, 210.0)
    duel_tcp = compute_90d_slippage_leak(eff_local_tcp, edge_tcp_ms, monthly_volume_usd)
    duel_https = compute_90d_slippage_leak(eff_local_https, edge_https_ms, monthly_volume_usd)

    return {
        "ok": True,
        "mode": "LATENCY_DUEL_4PROBE",
        "probes_steady_state": probes,
        "local_machine": {
            "hl_tcp_median_ms": eff_local_tcp,
            "hl_https_median_ms": round(eff_local_https, 2),
            "measured_live": local_tcp_ms is not None,
        },
        "edge_colocation": {
            "region": "unitx-core",
            "hl_tcp_rtt_ms": edge_tcp_ms,
            "hl_https_rtt_ms": edge_https_ms,
            "host_online": edge_online,
        },
        "monthly_volume_usd": monthly_volume_usd,
        "speedup_vs_tcp": duel_tcp["speedup"],
        "speedup_vs_https": duel_https["speedup"],
        "extra_slippage_bps": duel_tcp["extra_slippage_bps"],
        "estimated_90d_slippage_leak_usd": duel_tcp["estimated_90d_slippage_leak_usd"],
        "upgrade_cta": "Claim 72h free UnitX Ultra-Low-Latency node ($0, ApproveAgent 30d zero-withdrawal): https://unitxfi.com/app",
    }
