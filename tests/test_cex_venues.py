"""Unit tests for W7 VenueAdapter (OKX V5 + Binance) and 3 CEX Safety Locks."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from fastbrain.venues import (
    BinanceFuturesAdapter,
    CexSafetyError,
    CexVenueCredentials,
    OkxV5Adapter,
    assert_cex_bluechip_symbol,
    read_tmpfs_secret_once,
)


class TestCexVenues(unittest.TestCase):
    def test_lock1_rejects_withdrawal_permission_keys(self) -> None:
        okx = OkxV5Adapter(CexVenueCredentials("OKX_V5", "k", "s", "p", egress_ip="203.0.113.10", dry_run=True))
        # Trade-only passes
        res = asyncio.run(okx.verify_zero_withdrawal_key({"perm": "read_only,trade"}))
        self.assertTrue(res["zero_withdrawal_verified"])
        # Withdraw scope rejected
        with self.assertRaises(CexSafetyError) as ctx1:
            asyncio.run(okx.verify_zero_withdrawal_key({"perm": "read_only,trade,withdraw"}))
        self.assertEqual(ctx1.exception.code, "E_CEX_WITHDRAWAL_PERMISSION_REJECTED")

        bn = BinanceFuturesAdapter(CexVenueCredentials("BINANCE_FUTURES", "k", "s", egress_ip="203.0.113.10", dry_run=True))
        res2 = asyncio.run(bn.verify_zero_withdrawal_key({"enableFutures": True, "enableWithdrawals": False}))
        self.assertTrue(res2["zero_withdrawal_verified"])
        with self.assertRaises(CexSafetyError) as ctx2:
            asyncio.run(bn.verify_zero_withdrawal_key({"enableFutures": True, "enableWithdrawals": True}))
        self.assertEqual(ctx2.exception.code, "E_CEX_WITHDRAWAL_PERMISSION_REJECTED")

    def test_lock2_bluechip_whitelist_blocks_illiquid_wash_theft(self) -> None:
        self.assertEqual(assert_cex_bluechip_symbol("ETH-USDT-SWAP"), "ETH")
        self.assertEqual(assert_cex_bluechip_symbol("WBETHUSDT"), "WBETH")
        self.assertEqual(assert_cex_bluechip_symbol("BNSOL-USDT"), "BNSOL")
        okx = OkxV5Adapter(CexVenueCredentials("OKX_V5", "k", "s", "p", dry_run=True))
        res = asyncio.run(okx.submit_order("BTC-USDT-SWAP", "SHORT", 1000.0, 90000.0, cloid="cl-1"))
        self.assertTrue(res["ok"])
        with self.assertRaises(CexSafetyError) as ctx:
            asyncio.run(okx.submit_order("SCAMCOIN999USDT", "LONG", 1000.0, 0.001, cloid="cl-2"))
        self.assertEqual(ctx.exception.code, "E_CEX_ILLIQUID_SYMBOL_BLOCKED")

    def test_lock3_tmpfs_secret_read_and_unlink_and_kill_switch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cex.secret"
            p.write_text("top-secret-key", encoding="utf-8")
            val = read_tmpfs_secret_once(p)
            self.assertEqual(val, "top-secret-key")
            self.assertFalse(p.exists())

        bn = BinanceFuturesAdapter(CexVenueCredentials("BINANCE_FUTURES", "k", "s", dry_run=True))
        halt = asyncio.run(bn.emergency_halt_account())
        self.assertTrue(halt["halted"])
        self.assertTrue(halt["stops_preserved"])
        self.assertLess(halt["elapsed_ms"], 500.0)


if __name__ == "__main__":
    unittest.main()
