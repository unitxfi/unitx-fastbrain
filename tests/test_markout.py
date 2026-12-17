"""Unit tests for W6 microsecond Markout execution fingerprint recorder."""
from __future__ import annotations

import unittest

from fastbrain.markout import MarkoutRecorder


class TestMarkoutRecorder(unittest.TestCase):
    def test_microsecond_markout_and_cumulative_slippage_saved(self) -> None:
        rec = MarkoutRecorder(node_id="UXN-0001")
        fp1 = rec.record(
            order_ref="ord-001",
            symbol="ETH",
            side="LONG",
            notional_usd=25_000.0,
            t_signal_us=1_000_000,
            t_send_us=1_001_100,
            t_fill_us=1_003_800,
            mid_0=2500.5,
            mid_500ms=2503.0,
            mid_5s=2506.0,
            fill_px=2500.0,
            tx_hash="0xabc123",
            code_sha256="sha256:deadbeef",
        )
        self.assertEqual(fp1.send_latency_us, 1100)
        self.assertEqual(fp1.fill_latency_us, 2700)
        self.assertAlmostEqual(fp1.total_exec_ms, 3.8, places=2)
        self.assertGreater(fp1.markout_500ms_bps, 10.0)
        self.assertGreater(fp1.markout_5s_bps, 20.0)
        self.assertGreater(fp1.slippage_saved_usd, 4.0)

        fp2 = rec.record(
            order_ref="ord-002",
            symbol="BTC",
            side="SHORT",
            notional_usd=10_000.0,
            t_signal_us=2_000_000,
            t_send_us=2_000_900,
            t_fill_us=2_004_000,
            mid_0=80000.0,
            mid_500ms=79920.0,
            mid_5s=79840.0,
            fill_px=80000.0,
        )
        self.assertAlmostEqual(fp2.markout_500ms_bps, 10.0, places=1)
        self.assertEqual(rec.fills_count, 2)
        self.assertAlmostEqual(
            rec.cumulative_slippage_saved_usd,
            round(fp1.slippage_saved_usd + fp2.slippage_saved_usd, 2),
            places=2,
        )


if __name__ == "__main__":
    unittest.main()
