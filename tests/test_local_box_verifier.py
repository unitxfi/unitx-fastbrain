"""Offline Local-Box Quant IDE Verifier test (`unitx-fastbrain verify`)."""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastbrain.verifier import run_local_l1_logic_check, verify_local_strategy_file  # noqa: E402


def test_local_box_l1_blocks_lookahead_and_passes_bundled_strategy():
    bad = run_local_l1_logic_check("def on_tick(ctx):\n    x = s.shift(-2)\n    return []\n")
    assert bad["passed"] is False
    assert bad["errors"][0]["code"] == "LOOKAHEAD_SHIFT_NEG"

    strat_file = ROOT / "strategies" / "02_dip_ratchet_sniper.py"
    if strat_file.exists():
        res = asyncio.run(verify_local_strategy_file(strat_file))
        assert res["ok"] is True
        assert res["mode"] == "UNITX_LOCAL_BOX_ZERO_VISIBILITY"
        assert res["l1_static"]["passed"] is True
        assert res["code_sha256"].startswith("sha256:")
        assert len(res["policy_envelope_5lines"]) == 5
    else:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
            tf.write("def on_tick(ctx):\n    return []\n")
            p = Path(tf.name)
        try:
            l1 = run_local_l1_logic_check(p.read_text(encoding="utf-8"))
            assert l1["passed"] is True
        finally:
            p.unlink(missing_ok=True)
