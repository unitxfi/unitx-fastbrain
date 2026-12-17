"""Unit tests for Iron Risk Cage: idempotency, leverage cap, whitelist, monotonic ratchet & DeFi guard."""
from __future__ import annotations

import os
import tempfile
import unittest

from fastbrain.config import FastBrainConfig, read_secret_from_env_or_tmpfs
from fastbrain.risk_cage import IronRiskCage
from unitx_sdk.types import AccountSnapshot, Intent, PositionSnapshot


class TestIronRiskCage(unittest.TestCase):
    def test_tmpfs_secret_read_and_unlink(self) -> None:
        _test_tmpfs_secret_read_and_unlink()

    def test_five_gate_iron_risk_cage_blocks_snowball_and_leverage(self) -> None:
        _test_five_gate_iron_risk_cage_blocks_snowball_and_leverage()

    def test_defi_whitelist_and_zero_unlimited_approval(self) -> None:
        _test_defi_whitelist_and_zero_unlimited_approval()

    def test_monotonic_two_phase_ratchet_never_moves_backward(self) -> None:
        _test_monotonic_two_phase_ratchet_never_moves_backward()

    def test_line6_anti_churn_fee_burn_cap_and_profit_exemption(self) -> None:
        _test_line6_anti_churn_fee_burn_cap_and_profit_exemption()

    def test_shadow_twin_zero_real_orders_15bps(self) -> None:
        _test_shadow_twin_zero_real_orders_15bps()


def _test_tmpfs_secret_read_and_unlink() -> None:
    with tempfile.NamedTemporaryFile("w", delete=False) as tf:
        tf.write("ephemeral_test_token_only")
        path = tf.name
    os.environ["TEST_SECRET_FILE"] = path
    try:
        val = read_secret_from_env_or_tmpfs("TEST_SECRET_ENV", "TEST_SECRET_FILE", unlink_file=True)
        assert val == "ephemeral_test_token_only"
        assert not os.path.exists(path), "tmpfs secret file MUST be unlinked immediately after RAM read"
    finally:
        os.environ.pop("TEST_SECRET_FILE", None)


def _test_five_gate_iron_risk_cage_blocks_snowball_and_leverage() -> None:
    cfg = FastBrainConfig(wallet_address="0x1111111111111111111111111111111111111111", max_leverage=2.0, max_single_order_usd=200.0)
    cage = IronRiskCage(cfg)
    acct = AccountSnapshot(equity_usd=100.0, total_notional_usd=0.0, max_leverage_cap=2.0, max_open_holdings=2)

    # 1. Non-whitelisted illiquid coin rejected
    v_coin = cage.evaluate_intent(Intent(kind="OPEN_PERP", coin="MEMESCAMPUMP", side="LONG", notional_usd=50.0, max_leverage=1.5), acct, {}, 1_000_000)
    assert not v_coin.approved and v_coin.code == "E_COIN_NOT_WHITELISTED"

    # 2. Leverage > 2.0x rejected
    v_lev = cage.evaluate_intent(Intent(kind="OPEN_PERP", coin="ETH", side="LONG", notional_usd=50.0, max_leverage=5.0), acct, {}, 1_000_000)
    assert not v_lev.approved and v_lev.code == "E_LEVERAGE_CAP_BREACH"

    # 3. Valid order passes
    v_ok = cage.evaluate_intent(Intent(kind="OPEN_PERP", coin="ETH", side="LONG", notional_usd=100.0, max_leverage=2.0), acct, {}, 1_000_000)
    assert v_ok.approved and v_ok.cloid.startswith("0x") and len(v_ok.cloid) == 34

    # 4. Duplicate order inside same 60s bucket blocked by cloid
    v_dup = cage.evaluate_intent(Intent(kind="OPEN_PERP", coin="ETH", side="LONG", notional_usd=100.0, max_leverage=2.0), acct, {}, 1_005_000)
    assert not v_dup.approved and v_dup.code == "E_DUPLICATE_CLOID"

    # 5. Same-coin snowball doubling blocked when position exists
    existing = {"ETH": PositionSnapshot(coin="ETH", side="LONG", size=0.05, entry_px=2000.0, mark_px=2000.0, notional_usd=100.0, unrealized_pnl_pct=0.0)}
    v_snow = cage.evaluate_intent(Intent(kind="OPEN_PERP", coin="ETH", side="LONG", notional_usd=50.0, max_leverage=2.0), acct, existing, 1_120_000)
    assert not v_snow.approved and v_snow.code == "E_SAME_COIN_POSITION_EXISTS"


def _test_defi_whitelist_and_zero_unlimited_approval() -> None:
    cfg = FastBrainConfig(wallet_address="0x1111111111111111111111111111111111111111")
    cage = IronRiskCage(cfg)
    acct = AccountSnapshot(equity_usd=1000.0)

    v_inf = cage.evaluate_intent(
        Intent(kind="DEFI_ESCAPE", protocol="aave-v3", asset="USDC", contract_address="0xa238dd80c259a72e81d7e4664a9801593f98d1c5", unlimited_approval=True),
        acct, {}, 1_000_000,
    )
    assert not v_inf.approved and v_inf.code == "E_UNLIMITED_APPROVAL_BLOCKED"

    v_phish = cage.evaluate_intent(
        Intent(kind="DEFI_ESCAPE", protocol="aave-v3", asset="USDC", contract_address="0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"),
        acct, {}, 1_000_000,
    )
    assert not v_phish.approved and v_phish.code == "E_DEFI_CONTRACT_NOT_WHITELISTED"

    v_good = cage.evaluate_intent(
        Intent(kind="DEFI_ESCAPE", protocol="aave-v3", asset="USDC", contract_address="0xa238dd80c259a72e81d7e4664a9801593f98d1c5"),
        acct, {}, 1_000_000,
    )
    assert v_good.approved


def _test_monotonic_two_phase_ratchet_never_moves_backward() -> None:
    cfg = FastBrainConfig(hard_stop_pct=1.8, ratchet_stage1_trigger_pct=0.8, ratchet_stage1_lock_pct=0.2, ratchet_stage2_trigger_pct=1.6, ratchet_stage2_lock_pct=0.9)
    cage = IronRiskCage(cfg)

    # Unprotected position -> initial native hard stop at -1.8% ($98.20)
    pos0 = PositionSnapshot(coin="SOL", side="LONG", size=1.0, entry_px=100.0, mark_px=100.0, notional_usd=100.0, unrealized_pnl_pct=0.0, stop_px=None)
    p0 = cage.compute_survival_stop_plan(pos0, 1_000_000)
    assert p0 is not None and p0.reason == "NATIVE_HARD_STOP" and abs(p0.trigger_px - 98.2) < 1e-4

    # Profit +1.0% -> Stage 1 breakeven lock at +0.2% ($100.20)
    pos1 = PositionSnapshot(coin="SOL", side="LONG", size=1.0, entry_px=100.0, mark_px=101.0, notional_usd=101.0, unrealized_pnl_pct=1.0, stop_px=98.2)
    p1 = cage.compute_survival_stop_plan(pos1, 1_010_000)
    assert p1 is not None and p1.reason == "RATCHET_STAGE1_BREAKEVEN" and abs(p1.trigger_px - 100.2) < 1e-4

    # Profit +1.8% -> Stage 2 lock at +0.9% ($100.90)
    pos2 = PositionSnapshot(coin="SOL", side="LONG", size=1.0, entry_px=100.0, mark_px=101.8, notional_usd=101.8, unrealized_pnl_pct=1.8, stop_px=100.2)
    p2 = cage.compute_survival_stop_plan(pos2, 1_020_000)
    assert p2 is not None and p2.reason == "RATCHET_STAGE2_LOCK" and abs(p2.trigger_px - 100.9) < 1e-4

    # Pullback to +0.5% -> stop MUST stay at 100.90 (never moves backward!)
    pos3 = PositionSnapshot(coin="SOL", side="LONG", size=1.0, entry_px=100.0, mark_px=100.5, notional_usd=100.5, unrealized_pnl_pct=0.5, stop_px=100.9)
    assert cage.compute_survival_stop_plan(pos3, 1_030_000) is None


def _test_line6_anti_churn_fee_burn_cap_and_profit_exemption() -> None:
    cfg = FastBrainConfig(wallet_address="0x1111111111111111111111111111111111111111", daily_max_fee_burn_pct=0.25)
    cage = IronRiskCage(cfg)
    now_ms = 1_700_000_000_000
    # Equity = $1,000 -> 0.25% daily fee burn cap = $2.50. Already burned $2.45 with $0 realized profit.
    acct_churn = AccountSnapshot(equity_usd=1000.0, daily_fees_usd=2.45, daily_realized_pnl_usd=0.0)
    v_block = cage.evaluate_intent(
        Intent(kind="OPEN_PERP", coin="BTC", side="LONG", notional_usd=200.0, max_leverage=2.0),
        acct_churn, {}, now_ms,
    )
    assert not v_block.approved and v_block.code == "E_FEE_CHURN_CAP_BREACH"

    # Risk-reducing CLOSE_PERP is STILL 100% permitted even when fee burn cap is hit!
    pos = {"BTC": PositionSnapshot(coin="BTC", side="LONG", size=0.002, entry_px=95000.0, mark_px=95000.0, notional_usd=190.0, unrealized_pnl_pct=0.0)}
    v_close = cage.evaluate_intent(Intent(kind="CLOSE_PERP", coin="BTC", pct=1.0), acct_churn, pos, now_ms)
    assert v_close.approved and v_close.code == "APPROVED_CLOSE"

    # Exempt ONLY when daily realized net profit >= 3.0x projected daily fees ($2.60 * 3 = $7.80 -> $10.00 passes)
    acct_profit = AccountSnapshot(equity_usd=1000.0, daily_fees_usd=2.45, daily_realized_pnl_usd=10.0)
    v_ok = cage.evaluate_intent(
        Intent(kind="OPEN_PERP", coin="ETH", side="LONG", notional_usd=200.0, max_leverage=2.0),
        acct_profit, {}, now_ms,
    )
    assert v_ok.approved and v_ok.code == "APPROVED_OPEN_PERP"


def _test_shadow_twin_zero_real_orders_15bps() -> None:
    import asyncio
    from pathlib import Path
    from fastbrain.shadow_runner import ShadowTwinRunner
    from unitx_sdk.types import PerpSnapshot, UnitXContext

    src = (
        "from unitx_sdk.types import Intent\n"
        "def on_tick(ctx):\n"
        "    if not ctx.has_position('BTC'):\n"
        "        return [Intent(kind='OPEN_PERP', coin='BTC', side='LONG', notional_usd=200.0, max_leverage=2.0)]\n"
        "    return [Intent(kind='CLOSE_PERP', coin='BTC', pct=1.0)]\n"
    )
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "shadow_strategy.py"
        sp.write_text(src, encoding="utf-8")
        runner = ShadowTwinRunner(str(sp), report_dir=Path(td), initial_equity_usd=1000.0, fee_bps=15.0)
        ctx1 = UnitXContext(ts_ms=1_000_000, account=AccountSnapshot(equity_usd=1000.0), perps={"BTC": PerpSnapshot("BTC", 100_000.0)})
        rep1 = asyncio.run(runner.step(ctx1, 1000.0))
        assert rep1 is not None and rep1["real_orders"] == 0 and rep1["shadow_trades"] == 1
        assert rep1["shadow_equity_usd"] < 1000.0  # 15bps open friction applied
        ctx2 = UnitXContext(ts_ms=1_005_000, account=AccountSnapshot(equity_usd=1000.0), perps={"BTC": PerpSnapshot("BTC", 100_000.0)})
        rep2 = asyncio.run(runner.step(ctx2, 1000.0))
        assert rep2 is not None and rep2["real_orders"] == 0 and rep2["shadow_trades"] == 2
        assert abs(rep2["shadow_equity_usd"] - 999.40) < 0.05  # $200 * 30bps round-trip = $0.60
        assert (Path(td) / "shadow_report.json").is_file()
