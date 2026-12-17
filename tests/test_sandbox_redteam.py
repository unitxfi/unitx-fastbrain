"""Red-team security tests for Untrusted Sandbox: malicious imports, dunder escape, infinite loop 500ms kill."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from fastbrain.sandbox_worker import PersistentSandboxRunner, ast_preflight_check
from unitx_sdk.types import AccountSnapshot, UnitXContext


class TestSandboxRedTeam(unittest.TestCase):
    def test_ast_preflight_rejects_malicious_payloads(self) -> None:
        payloads = [
            "import os\ndef on_tick(ctx):\n    os.system('id')\n    return []\n",
            "import socket\ndef on_tick(ctx):\n    return []\n",
            "import requests\ndef on_tick(ctx):\n    return []\n",
            "def on_tick(ctx):\n    return ().__class__.__base__.__subclasses__()\n",
            "def on_tick(ctx):\n    eval('1+1')\n    return []\n",
            "def on_tick(ctx):\n    open('/etc/passwd')\n    return []\n",
        ]
        for mal in payloads:
            violations = ast_preflight_check(mal)
            self.assertGreaterEqual(len(violations), 1, f"Should reject: {mal}")

    def test_persistent_sandbox_50ms_guillotine_and_5_strike_auto_pause(self) -> None:
        infinite_loop_src = (
            "from unitx_sdk import UnitXContext\n"
            "def on_tick(ctx: UnitXContext):\n"
            "    x = 0\n"
            "    while True:\n"
            "        x += 1\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
            tf.write(infinite_loop_src)
            path = Path(tf.name)

        async def _run() -> None:
            runner = PersistentSandboxRunner(path, timeout_ms=50, max_consecutive_timeouts=5)
            try:
                await runner.start()
                ctx = UnitXContext(ts_ms=1_000_000, account=AccountSnapshot(equity_usd=1000.0))
                # Strikes 1..4 trigger 50ms guillotine without pausing
                for strike in range(1, 5):
                    intents, _, err = await runner.invoke_tick(ctx)
                    self.assertEqual(intents, [])
                    self.assertEqual(err, "E_SANDBOX_TIMEOUT_50MS")
                    self.assertEqual(runner.consecutive_timeouts, strike)
                    self.assertFalse(runner.paused)
                # Strike 5 triggers automatic pause (preserving Trusted Shell survival stops)
                intents, _, err = await runner.invoke_tick(ctx)
                self.assertEqual(intents, [])
                self.assertEqual(err, "E_SANDBOX_PAUSED_TIMEOUT_5X")
                self.assertTrue(runner.paused)
                # Subsequent ticks short-circuit immediately with E_SANDBOX_FROZEN
                intents, _, err = await runner.invoke_tick(ctx)
                self.assertEqual(intents, [])
                self.assertEqual(err, "E_SANDBOX_FROZEN")
            finally:
                await runner.stop()
                path.unlink(missing_ok=True)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
