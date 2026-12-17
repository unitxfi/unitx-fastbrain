"""Comprehensive CI Gate for UnitX FastBrain Strategy Pack v2 (20 MIT Strategies).

Verifies every single strategy in `strategies/` across 5 institutional quality gates:
  1. L1 Static AST Security Sandbox (`ast_preflight_check`) + `PARAMS_SCHEMA` & `BEHAVIOR_SUMMARY`.
  2. Canonical AST Alpha-Renaming Anti-Clone Dedup (`verify_catalog_pr.py`).
  3. 20-Scenario Crypto + DeFi + Cross-Market Crash Torture Bench (`Grade S/A`, `0` duplicates, `>=19/20` survival).
  4. L2 Toxic Fuzz Torture (NaN/Inf, zero equity, -20% single-bar flash crash, empty markets, Sensum RED flip).
  5. L3 >=15bps Real-Friction Multi-Regime Replay + Runtime Slider Parameter Override + Anti-Churn Check.
"""
from __future__ import annotations

import asyncio
import json
import math
import unittest
from pathlib import Path

from fastbrain.bench import run_latency_duel_bench, run_torture_bench
from fastbrain.cli import main as cli_main
from fastbrain.sandbox_worker import ast_preflight_check, load_strategy_callable
from scripts.verify_catalog_pr import extract_strategy_metadata, verify_catalog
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

ROOT = Path(__file__).resolve().parent.parent
STRATEGIES_DIR = ROOT / "strategies"
CATALOG_PATH = STRATEGIES_DIR / "catalog.json"


class TestBenchAndStrategies(unittest.TestCase):
    def test_all_20_mit_strategies_pass_ast_and_20_scenario_bench(self) -> None:
        blueprints = sorted(STRATEGIES_DIR.glob("*.py"))
        self.assertEqual(len(blueprints), 20, f"Expected 20 Strategy Pack v2 blueprints, found {len(blueprints)}")
        for strategy_path in blueprints:
            src = strategy_path.read_text(encoding="utf-8")
            self.assertEqual(ast_preflight_check(src), [], f"AST failed for {strategy_path.name}")
            report = asyncio.run(run_torture_bench(strategy_path))
            self.assertTrue(report["ok"], f"Bench not ok for {strategy_path.name}")
            self.assertEqual(report["scenarios_total"], 20)
            self.assertEqual(report["duplicate_orders"], 0, f"Duplicate orders in {strategy_path.name}")
            self.assertIn(report["grade"], ("S", "A"), f"{strategy_path.name} got grade {report['grade']}")
            self.assertGreaterEqual(report["survived_count"], 19, f"{strategy_path.name} survived < 19/20")

    def test_catalog_pr_gate_and_category_balance(self) -> None:
        errors = verify_catalog(CATALOG_PATH)
        self.assertEqual(errors, [], "Catalog PR gate errors:\n" + "\n".join(errors))
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        entries = data["strategies"]
        self.assertEqual(len(entries), 20)
        cat_counts: dict[str, int] = {}
        for item in entries:
            cat = item["category"]
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            self.assertEqual(item["license"], "MIT")
            self.assertTrue(item["params_schema"], f"{item['strategy_id']} missing catalog params_schema")
            self.assertTrue(item["behavior_summary"], f"{item['strategy_id']} missing catalog behavior_summary")
        self.assertEqual(
            cat_counts,
            {
                "YIELD_ARBITRAGE": 5,
                "SHIELD_DIP_SNIPER": 5,
                "TREND_MOMENTUM": 5,
                "EVENT_PREDICTION": 5,
            },
        )

    def test_l2_toxic_fuzz_all_20_strategies(self) -> None:
        """Feed extreme toxic payloads (NaN/Inf, zero equity, -20% wick, RED light, empty feeds)."""
        toxic_contexts = [
            # 1. Completely empty feeds + zero equity
            UnitXContext(ts_ms=1_765_000_000_000, account=AccountSnapshot(equity_usd=0.0, daily_drawdown_pct=-9.9)),
            # 2. NaN & Inf poisoned market data
            UnitXContext(
                ts_ms=1_765_000_060_000,
                account=AccountSnapshot(equity_usd=1000.0, daily_drawdown_pct=-1.0),
                perps={
                    "BTC": PerpSnapshot("BTC", float("nan"), float("inf"), float("-inf"), float("nan"), float("nan"), float("nan"), float("inf")),
                    "ETH": PerpSnapshot("ETH", -5.0, float("nan"), -25.0, -30.0, float("inf"), -100.0, 500.0),
                },
                defi_pools={"aave-v3:base:USDC": DefiPoolSnapshot("aave-v3", "base", "USDC", supply_apy_pct=float("nan"), borrow_apy_pct=float("inf"), health_factor=0.5, peg_deviation_bps=-2000.0, data_fresh=True)},
                poly_markets={"toxic": PolySnapshot("toxic", "Test", float("nan"), float("inf"), float("nan"), "BTC")},
                sensum_map={"BTC": SensumSignal("BTC", "RED", float("nan")), "ETH": SensumSignal("ETH", "RED", 1.0)},
                tail_map={"BTC": TailRiskSnapshot("BTC", float("nan"), 0.0, 0.0, float("-inf"), float("nan"))},
                positions={"BTC": PositionSnapshot("BTC", "LONG", 0.01, 90000.0, 72000.0, 720.0, -20.0, 5.0)},
            ),
            # 3. Sudden -20% flash crash wick with RED Sensum + slider override extremes
            UnitXContext(
                ts_ms=1_765_000_120_000,
                account=AccountSnapshot(equity_usd=2500.0, daily_drawdown_pct=-4.8),
                perps={
                    "BTC": PerpSnapshot("BTC", 76000.0, -12.0, -20.0, -22.0, -85.0, 5e8, 35.0),
                    "ETH": PerpSnapshot("ETH", 2200.0, -14.0, -22.0, -25.0, -90.0, 3e8, 40.0),
                    "SOL": PerpSnapshot("SOL", 110.0, -15.0, -24.0, -28.0, -110.0, 1e8, 45.0),
                    "NVDA": PerpSnapshot("NVDA", 120.0, -8.0, -12.0, -14.0, 0.0, 2e7, 25.0),
                },
                sensum_map={c: SensumSignal(c, "RED", 0.95) for c in ("BTC", "ETH", "SOL", "NVDA")},
                tail_map={c: TailRiskSnapshot(c, -18.0, -3.0, 2.0, -24.0, -0.8) for c in ("BTC", "ETH", "SOL", "NVDA")},
                positions={
                    "BTC": PositionSnapshot("BTC", "LONG", 0.02, 95000.0, 76000.0, 1520.0, -20.0, 2.5),
                    "ETH": PositionSnapshot("ETH", "LONG", 0.5, 2800.0, 2200.0, 1100.0, -21.4, 2.5),
                },
                brain=BrainSnapshot(action="EMERGENCY_DERISK", target_max_leverage=1.0),
                state={"params": {"hard_stop_pct": float("nan"), "max_leverage": 999.0}},
            ),
        ]

        for strategy_path in sorted(STRATEGIES_DIR.glob("*.py")):
            src = strategy_path.read_text(encoding="utf-8")
            _, fn = load_strategy_callable(src)
            for idx, ctx in enumerate(toxic_contexts):
                intents = fn(ctx)
                self.assertIsInstance(intents, list, f"{strategy_path.name} toxic[{idx}] did not return list")
                for intent in intents:
                    self.assertTrue(math.isfinite(intent.notional_usd), f"{strategy_path.name} emitted non-finite notional")
                    self.assertTrue(math.isfinite(intent.hard_stop_pct), f"{strategy_path.name} emitted non-finite hard_stop")
                    self.assertTrue(math.isfinite(intent.max_leverage), f"{strategy_path.name} emitted non-finite leverage")
                    self.assertLessEqual(intent.max_leverage, 3.0, f"{strategy_path.name} exceeded 3x safety cap")

    def test_l3_15bps_friction_replay_and_slider_overrides(self) -> None:
        """Verify runtime slider parameter injection & >=15bps friction anti-churn across all 20 strategies."""
        for strategy_path in sorted(STRATEGIES_DIR.glob("*.py")):
            src = strategy_path.read_text(encoding="utf-8")
            params_schema, _ = extract_strategy_metadata(src)
            _, fn = load_strategy_callable(src)

            # Inject every slider at its default override and simulate 12 realistic ticks with position state & 15bps friction
            override_params = {p["key"]: p["default"] for p in params_schema}
            state: dict = {"params": override_params}
            positions: dict[str, PositionSnapshot] = {}
            equity = 5000.0
            total_notional_traded = 0.0
            total_fees_15bps = 0.0
            btc_series = [95000, 95150, 94400, 93800, 94600, 95500, 96200, 96900, 96400, 95800, 96700, 97400]

            for step, px in enumerate(btc_series):
                prev = btc_series[max(0, step - 1)]
                prev2 = btc_series[max(0, step - 2)]
                c5 = ((px - prev) / prev) * 100.0
                c15 = ((px - prev2) / prev2) * 100.0
                perps = {
                    "BTC": PerpSnapshot("BTC", float(px), c5, c15, 2.4, 22.0, 2.5e8 + step * 6e6, 2.0),
                    "ETH": PerpSnapshot("ETH", float(px) * 0.032, c5 * 1.3, c15 * 1.4, 3.5, 28.0, 1.4e8 + step * 4e6, 2.5),
                    "SOL": PerpSnapshot("SOL", float(px) * 0.0018, c5 * 1.5, c15 * 1.6, -1.2, -12.0, 8e7, 3.0),
                    "HYPE": PerpSnapshot("HYPE", 28.0 + step * 0.2, c5 * 1.1, c15 * 1.2, 4.1, 24.0, 5e7, 3.5),
                    "NVDA": PerpSnapshot("NVDA", 140.0 + step * 0.8, 0.7, 1.3, 2.2, 0.0, 3e7, 5.0),
                }
                # Mark open positions to market
                for c_key, pos_old in list(positions.items()):
                    if c_key in perps:
                        mpx = perps[c_key].mark_px
                        pnl_p = (((mpx - pos_old.entry_px) / pos_old.entry_px) if pos_old.side == "LONG" else ((pos_old.entry_px - mpx) / pos_old.entry_px)) * 100.0
                        positions[c_key] = PositionSnapshot(c_key, pos_old.side, pos_old.size, pos_old.entry_px, mpx, pos_old.size * mpx, pnl_p, pos_old.leverage)

                ctx = UnitXContext(
                    ts_ms=1_765_700_000_000 + step * 300_000,
                    account=AccountSnapshot(equity_usd=equity, daily_drawdown_pct=0.0, daily_fees_usd=total_fees_15bps),
                    perps=perps,
                    defi_pools={
                        "aave-v3:base:USDC": DefiPoolSnapshot("aave-v3", "base", "USDC", supply_apy_pct=5.2, borrow_apy_pct=7.1, health_factor=2.4, data_fresh=True),
                        "morpho:base:USDC": DefiPoolSnapshot("morpho", "base", "USDC", supply_apy_pct=8.9, borrow_apy_pct=9.8, health_factor=2.4, data_fresh=True),
                        "pendle:arbitrum:WETH": DefiPoolSnapshot("pendle", "arbitrum", "WETH", supply_apy_pct=14.5, borrow_apy_pct=0.0, health_factor=9.99, data_fresh=True),
                    },
                    poly_markets={
                        "fed-cut-25bps": PolySnapshot("fed-cut-25bps", "Fed cut 25bps?", 68.0, 16.0 if step == 4 else 1.0, 250_000.0, "BTC"),
                    },
                    sensum_map={c: SensumSignal(c, "GREEN", 0.25) for c in ("BTC", "ETH", "SOL", "HYPE", "NVDA")},
                    tail_map={c: TailRiskSnapshot(c, -5.2, 0.4, 5.8, -7.1, 0.1) for c in ("BTC", "ETH", "SOL", "HYPE", "NVDA")},
                    positions=dict(positions),
                    custom_signals={"us_equity_session": {"is_open_window": True}, "whale_flow": {"BTC": 1_800_000.0}},
                    state=state,
                )
                intents = fn(ctx)
                for intent in intents:
                    if intent.kind == "OPEN_PERP" and intent.coin in perps and intent.coin not in positions:
                        mpx = perps[intent.coin].mark_px
                        positions[intent.coin] = PositionSnapshot(
                            intent.coin, intent.side, intent.notional_usd / mpx, mpx, mpx, intent.notional_usd, 0.0, intent.max_leverage
                        )
                        total_notional_traded += intent.notional_usd
                        total_fees_15bps += intent.notional_usd * 0.0015  # 15bps real friction
                    elif intent.kind == "CLOSE_PERP" and intent.coin in positions:
                        closed = positions.pop(intent.coin)
                        total_fees_15bps += closed.notional_usd * intent.pct * 0.0015

            # Anti-churn hard redline: 15bps fees over replay must never exceed 0.25% of equity in 1 hour
            fee_drag_pct = (total_fees_15bps / equity) * 100.0
            self.assertLessEqual(
                fee_drag_pct,
                0.25,
                f"{strategy_path.name} breached 0.25% anti-churn fee redline ({fee_drag_pct:.4f}%)",
            )

    def test_latency_duel_bench_cli_offline(self) -> None:
        res = run_latency_duel_bench(monthly_volume_usd=150_000.0, offline=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "LATENCY_DUEL_4PROBE")
        self.assertGreater(res["speedup_vs_tcp"], 20.0)
        self.assertGreater(res["estimated_90d_slippage_leak_usd"], 50.0)
        rc = cli_main(["bench", "--latency", "--offline", "--volume", "150000"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
