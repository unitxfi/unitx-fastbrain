"""CLI entrypoint for `unitx-fastbrain` / `unitx` (bench, check, run)."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .bench import run_latency_duel_bench, run_torture_bench
from .config import FastBrainConfig
from .sandbox_worker import ast_preflight_check, compute_code_sha256
from .verifier import verify_local_strategy_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="unitx-fastbrain", description="UnitX Split-Zone Silicon Trader Kernel")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Run AST hygiene check & compute code_sha256")
    p_check.add_argument("strategy", type=Path)

    p_verify = sub.add_parser("verify", help="Run offline L1/L2/L3 Quant IDE verification (0 bytes uploaded)")
    p_verify.add_argument("strategy", type=Path)
    p_verify.add_argument("--json-out", type=Path, default=None)

    p_bench = sub.add_parser("bench", help="Run local vs UnitX Edge latency duel OR 20-scenario Torture Bench")
    p_bench.add_argument("strategy", type=Path, nargs="?", default=None)
    p_bench.add_argument("--latency", action="store_true", help="Measure 4-probe local vs UnitX Edge RTT & 90d slippage leak")
    p_bench.add_argument("--volume", type=float, default=100_000.0, help="Monthly volume USD for 90d slippage leak estimate")
    p_bench.add_argument("--offline", action="store_true", help="Skip live network probes (deterministic CI mode)")
    p_bench.add_argument("--scenarios", default="all")
    p_bench.add_argument("--json-out", type=Path, default=None)

    p_test = sub.add_parser("test", help="Alias for crash-suite replay test")
    p_test.add_argument("--crash-suite", action="store_true", default=True)
    p_test.add_argument(
        "--strategy",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "strategies" / "02_dip_ratchet_sniper.py",
    )

    p_run = sub.add_parser("run", help="Run Split-Zone Trusted Shell + Sandbox Worker")
    p_run.add_argument("--strategy", type=Path, required=True)
    p_run.add_argument("--once", action="store_true", help="Execute a single tick and exit")

    args = parser.parse_args(argv)

    if args.cmd == "check":
        src = args.strategy.read_text(encoding="utf-8")
        violations = ast_preflight_check(src)
        sha = compute_code_sha256(src)
        if violations:
            print(json.dumps({"ok": False, "code_sha256": sha, "violations": violations}, indent=2))
            return 1
        print(json.dumps({"ok": True, "code_sha256": sha, "violations": []}, indent=2))
        return 0

    if args.cmd == "verify":
        report = asyncio.run(verify_local_strategy_file(args.strategy))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if getattr(args, "json_out", None):
            args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if report.get("gate_passed") else 1

    if args.cmd == "bench" and (getattr(args, "latency", False) or args.strategy is None):
        report = run_latency_duel_bench(
            monthly_volume_usd=float(getattr(args, "volume", 100_000.0)),
            offline=bool(getattr(args, "offline", False)),
        )
        lm = report["local_machine"]
        tk = report["edge_colocation"]
        print(
            f"[UnitX Latency Duel · 4-Probe Median] "
            f"Local TCP={lm['hl_tcp_median_ms']}ms / HTTPS={lm['hl_https_median_ms']}ms "
            f"vs UnitX Edge TCP={tk['hl_tcp_rtt_ms']}ms / HTTPS={tk['hl_https_rtt_ms']}ms "
            f"| Speedup={report['speedup_vs_tcp']}x TCP ({report['speedup_vs_https']}x HTTPS) "
            f"| Est 90d Slippage Leak=${report['estimated_90d_slippage_leak_usd']:,.2f} "
            f"(@ ${report['monthly_volume_usd']:,.0f}/mo)"
        )
        if getattr(args, "json_out", None):
            args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0

    if args.cmd in ("bench", "test"):
        strat = args.strategy
        report = asyncio.run(run_torture_bench(strat))
        print(
            f"[UnitX Bench] {strat.name} | {report['code_sha256'][:20]}... | "
            f"Grade={report['grade']} | Survived={report['survived_count']}/{report['scenarios_total']} | "
            f"WorstDD={report['worst_drawdown_pct']}% | AvgProtected={report['avg_protected_pnl_pct']}% vs "
            f"Unprotected={report['avg_unprotected_pnl_pct']}% | Dups={report['duplicate_orders']}"
        )
        if getattr(args, "json_out", None):
            args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0 if report["grade"] in ("S", "A") and report["duplicate_orders"] == 0 else 1

    if args.cmd == "run":
        from .trusted_shell import TrustedShell

        cfg = FastBrainConfig.from_env()
        shell = TrustedShell(cfg, args.strategy)
        if args.once:
            async def _one() -> None:
                await shell.sandbox.start()
                try:
                    res = await shell.run_once()
                    print(json.dumps(res, indent=2))
                finally:
                    await shell.sandbox.stop()
                    await shell.hl.aclose()
                    await shell.brain.aclose()

            asyncio.run(_one())
        else:
            asyncio.run(shell.run_forever())
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
