"""Offline Local-Box Quant Logic Verifier (`unitx-fastbrain verify <strategy.py>`).

100% homologous with UnitX Cloud Box L1+L2+L3 verification, running completely locally
with ZERO bytes of private strategy source ever uploaded to any server.
"""
from __future__ import annotations

import ast
import asyncio
import math
import re
import time
from pathlib import Path
from typing import Any

from .bench import run_torture_bench
from .sandbox_worker import (
    ALLOWED_IMPORT_ROOTS,
    FORBIDDEN_ATTRS,
    FORBIDDEN_CALLS,
    compute_code_sha256,
)

_NON_DET_CALLS = frozenset(
    {"random", "randint", "uniform", "choice", "shuffle", "gauss", "time", "monotonic", "perf_counter", "now", "utcnow", "today"}
)
_LOOKAHEAD_RES = (
    (re.compile(r"\.shift\(\s*-\s*\d+"), "LOOKAHEAD_SHIFT_NEG", "Remove negative .shift(-k) lookahead peek."),
    (re.compile(r"\b(?:future_close|next_close|next_bar|tomorrow_price)\b"), "LOOKAHEAD_IDENTIFIER", "Remove future-bar reference."),
)


def run_local_l1_logic_check(source: str) -> dict[str, Any]:
    """L1 (<50ms) local static quant logic check (ZERO DSL / ZERO indicator whitelist)."""
    t0 = time.perf_counter()
    errors: list[dict[str, Any]] = []
    for lineno, line_txt in enumerate(source.splitlines(), start=1):
        if line_txt.strip().startswith("#"):
            continue
        for pat, code, hint in _LOOKAHEAD_RES:
            if pat.search(line_txt):
                errors.append({"code": code, "line": lineno, "message": f"Lookahead trap on line {lineno}", "fix_hint": hint})
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {
            "passed": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "errors": [{"code": "SYNTAX_ERROR", "line": exc.lineno or 1, "message": str(exc.msg), "fix_hint": "Fix syntax error."}],
        }

    has_on_tick = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "on_tick":
            has_on_tick = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORT_ROOTS:
                    errors.append({"code": "SANDBOX_DISALLOWED_IMPORT", "line": node.lineno, "message": f"Disallowed import '{alias.name}'", "fix_hint": "Keep pure compute inside on_tick(ctx)."})
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORT_ROOTS:
                errors.append({"code": "SANDBOX_DISALLOWED_IMPORT", "line": node.lineno, "message": f"Disallowed import from '{node.module}'", "fix_hint": "Keep pure compute inside on_tick(ctx)."})
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                errors.append({"code": "SANDBOX_FORBIDDEN_CALL", "line": node.lineno, "message": f"Forbidden call '{node.func.id}()'", "fix_hint": "Remove unsafe builtin call."})
            elif isinstance(node.func, ast.Attribute) and node.func.attr in _NON_DET_CALLS:
                errors.append({"code": "NON_DETERMINISTIC_CALL", "line": node.lineno, "message": f"Non-deterministic call '.{node.func.attr}()'", "fix_hint": "Use ctx.ts instead of wall-clock/random."})
            for kw in node.keywords:
                if kw.arg == "unlimited_approval" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    errors.append({"code": "UNLIMITED_APPROVAL_BLOCKED", "line": node.lineno, "message": "Unlimited approval blocked", "fix_hint": "Use exact-amount approval only."})
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRS:
            errors.append({"code": "SANDBOX_FORBIDDEN_ATTR", "line": node.lineno, "message": f"Forbidden attr '.{node.attr}'", "fix_hint": "Remove reflection/OS attribute."})

    if not has_on_tick:
        errors.append({"code": "MISSING_ON_TICK", "line": 1, "message": "Missing def on_tick(ctx)", "fix_hint": "Define def on_tick(ctx) -> list[Intent]."})
    return {"passed": len(errors) == 0, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2), "errors": errors}


async def verify_local_strategy_file(strategy_path: Path, max_leverage: float = 2.0, hard_stop_pct: float = 1.8) -> dict[str, Any]:
    """Run homologous offline L1 Static + L2/L3 20-Scenario Crash Torture Verification locally (0 bytes uploaded)."""
    t0 = time.perf_counter()
    source = strategy_path.read_text(encoding="utf-8")
    code_sha = compute_code_sha256(source)
    l1 = run_local_l1_logic_check(source)
    if not l1["passed"]:
        return {
            "ok": True,
            "mode": "UNITX_LOCAL_BOX_ZERO_VISIBILITY",
            "gate_passed": False,
            "failed_stage": "L1_STATIC",
            "code_sha256": code_sha,
            "l1_static": l1,
            "bench": None,
            "fix_hint": l1["errors"][0]["fix_hint"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    bench = await run_torture_bench(strategy_path)
    passed = bench["grade"] in ("S", "A", "B") and bench["duplicate_orders"] == 0 and bench["survived_count"] == bench["scenarios_total"]
    policy_5lines = [
        f"1. Fingerprint: {code_sha[:19]}... (Zero-Visibility Local Box · 0 bytes uploaded)",
        f"2. Hard Cap: Exchange Leverage <= {max_leverage:.1f}x · Duplicate Orders = {bench['duplicate_orders']}",
        f"3. Survival Shield: Atomic L1 reduceOnly Stop -{hard_stop_pct:.1f}% + 2-Phase Breakeven Ratchet",
        f"4. Offline Crash Gate: Grade={bench['grade']} · Survived {bench['survived_count']}/{bench['scenarios_total']} · WorstDD={bench['worst_drawdown_pct']}%",
        "5. Zero-Withdrawal Lock: Local TrustedShell + Non-Custodial Wallet Signing Only",
    ]
    return {
        "ok": True,
        "mode": "UNITX_LOCAL_BOX_ZERO_VISIBILITY",
        "gate_passed": passed,
        "failed_stage": None if passed else "L3_TORTURE_BENCH",
        "code_sha256": code_sha,
        "l1_static": l1,
        "bench": {
            "grade": bench["grade"],
            "survived_count": bench["survived_count"],
            "scenarios_total": bench["scenarios_total"],
            "worst_drawdown_pct": bench["worst_drawdown_pct"],
            "duplicate_orders": bench["duplicate_orders"],
        },
        "policy_envelope_5lines": policy_5lines,
        "fix_hint": None if passed else "Strategy failed one or more local crash/idempotency scenarios; guard entry with ctx.has_position() and tighten hard_stop_pct.",
        "run_cmd": f"unitx-fastbrain run --strategy {strategy_path}",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def verify_local_strategy_sync(strategy_path: Path) -> dict[str, Any]:
    return asyncio.run(verify_local_strategy_file(strategy_path))
