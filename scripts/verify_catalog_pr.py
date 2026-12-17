#!/usr/bin/env python3
"""UnitX Open-Source Strategy Catalog PR Gate (`Strategy Pack v2` · `MEMO-2026-016 / 028`).

Enforces 5 anti-hijack & production-safety invariants on every strategy in `strategies/`:
  1. L1 AST hygiene & synchronous entrypoint (`def on_tick(ctx) -> list[Intent]`, zero forbidden imports/calls).
  2. Canonical AST Alpha-Renaming Dedup: strips docstrings/comments and alpha-renames all local
     identifiers before hashing, blocking cosmetic copy-paste PRs trying to hijack Builder fee share.
  3. Declarative `PARAMS_SCHEMA` validation (`min <= default <= max`, `step > 0`, bilingual labels & descriptions).
  4. Bilingual 3-line `BEHAVIOR_SUMMARY` validation (`entry`, `stop_loss`, `profit_lock`).
  5. OPSEC zero-leak check (zero internal IPs, datacenter codes, or forbidden infrastructure leaks).
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastbrain.sandbox_worker import ast_preflight_check  # noqa: E402

# Generic pattern-based OPSEC guard (NEVER hardcode real IPs, hostnames, or entity names in public code!)
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
_ALLOWED_DOC_IP_PREFIXES = ("127.0.0.", "0.0.0.", "192.0.2.", "198.51.100.", "203.0.113.")
_CLOUD_REGION_RE = re.compile(
    r"\b(?:(?:ap|us|eu|sa|ca|me|af)-(?:north|south|east|west|central)(?:east|west)?-\d[a-z]?"
    r"|asia-(?:east|northeast|south|southeast)\d(?:-[a-z])?"
    r"|[a-z]{3,5}\d-az\d)\b",
    re.IGNORECASE,
)
_SECRET_RE = re.compile(r"(?:AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY)")


def _scan_generic_opsec(label: str, text: str) -> list[str]:
    errs: list[str] = []
    for ip in _IPV4_RE.findall(text):
        if not ip.startswith(_ALLOWED_DOC_IP_PREFIXES):
            errs.append(f"[{label}] Non-RFC5737 IPv4 literal blocked by OPSEC gate")
    if _CLOUD_REGION_RE.search(text):
        errs.append(f"[{label}] Cloud region/AZ identifier blocked by OPSEC gate")
    if _SECRET_RE.search(text):
        errs.append(f"[{label}] Secret/key material blocked by OPSEC gate")
    return errs


class _AlphaRenamer(ast.NodeTransformer):
    """Strip docstrings and normalize local identifier names so cosmetic clones produce identical AST hashes."""

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._counter = 0

    def _norm(self, name: str) -> str:
        keep = {
            "on_tick", "ctx", "Intent", "UnitXContext", "open_perp", "close_perp", "tighten_stop",
            "abs", "min", "max", "len", "sum", "round", "float", "int", "str", "bool", "dict", "list",
            "range", "enumerate", "zip", "sorted", "any", "all", "isinstance", "None", "True", "False",
            "math", "np", "numpy", "statistics", "PARAMS_SCHEMA", "BEHAVIOR_SUMMARY",
        }
        if name in keep or name.startswith("__"):
            return name
        if name not in self._map:
            self._counter += 1
            self._map[name] = f"v{self._counter}"
        return self._map[name]

    def _strip_docstring(self, body: list[ast.stmt]) -> list[ast.stmt]:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            return body[1:]
        return body

    def visit_Module(self, node: ast.Module) -> ast.AST:
        node.body = self._strip_docstring(node.body)
        return self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.body = self._strip_docstring(node.body)
        if node.name != "on_tick":
            node.name = self._norm(node.name)
        for arg in node.args.args + node.args.kwonlyargs:
            arg.arg = self._norm(arg.arg)
            arg.annotation = None
        node.returns = None
        return self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> ast.AST:
        node.id = self._norm(node.id)
        return node


def _stable_ast_serialize(node: Any) -> Any:
    """Version-invariant AST serializer (ignores Python 3.12+ empty `type_params` / `type_comment` drift)."""
    if isinstance(node, ast.AST):
        fields: list[Any] = [type(node).__name__]
        for fname, fval in ast.iter_fields(node):
            if fname in ("type_params", "type_comment", "kind", "is_lazy"):
                continue
            fields.append([fname, _stable_ast_serialize(fval)])
        return fields
    if isinstance(node, list):
        return [_stable_ast_serialize(x) for x in node]
    return node


def canonical_ast_sha256(source: str) -> str:
    """Compute alpha-renamed, Python-version-invariant structural AST SHA-256."""
    tree = ast.parse(source)
    norm_tree = _AlphaRenamer().visit(tree)
    ast.fix_missing_locations(norm_tree)
    dumped = json.dumps(_stable_ast_serialize(norm_tree), separators=(",", ":"), ensure_ascii=True)
    return "ast:" + hashlib.sha256(dumped.encode("utf-8")).hexdigest()


def extract_strategy_metadata(source: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Safely extract literal PARAMS_SCHEMA and BEHAVIOR_SUMMARY without executing strategy code."""
    tree = ast.parse(source)
    params_schema: list[dict[str, Any]] = []
    behavior_summary: dict[str, Any] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target = stmt.targets[0].id
            if target == "PARAMS_SCHEMA":
                val = ast.literal_eval(stmt.value)
                if isinstance(val, list):
                    params_schema = val
            elif target == "BEHAVIOR_SUMMARY":
                val = ast.literal_eval(stmt.value)
                if isinstance(val, dict):
                    behavior_summary = val
    return params_schema, behavior_summary


def validate_schema_and_behavior(sid: str, source: str) -> list[str]:
    errs: list[str] = []
    try:
        params_schema, behavior = extract_strategy_metadata(source)
    except Exception as exc:
        return [f"[{sid}] Failed to parse PARAMS_SCHEMA / BEHAVIOR_SUMMARY literals: {exc}"]

    if not params_schema:
        errs.append(f"[{sid}] Missing or empty PARAMS_SCHEMA")
    else:
        seen_keys: set[str] = set()
        for item in params_schema:
            if not isinstance(item, dict):
                errs.append(f"[{sid}] PARAMS_SCHEMA item must be a dict")
                continue
            k = str(item.get("key") or "")
            if not k or k in seen_keys:
                errs.append(f"[{sid}] Invalid or duplicate PARAMS_SCHEMA key '{k}'")
            seen_keys.add(k)
            for req in ("label_zh", "label_en", "desc_zh", "desc_en", "type", "min", "max", "step", "default"):
                if req not in item:
                    errs.append(f"[{sid}] PARAMS_SCHEMA[{k}] missing required field '{req}'")
            try:
                lo, hi, st, df = float(item["min"]), float(item["max"]), float(item["step"]), float(item["default"])
                if not (lo <= df <= hi) or st <= 0 or lo >= hi:
                    errs.append(f"[{sid}] PARAMS_SCHEMA[{k}] invalid bounds min={lo} default={df} max={hi} step={st}")
            except Exception:
                errs.append(f"[{sid}] PARAMS_SCHEMA[{k}] non-numeric bounds")

    for lang in ("zh", "en"):
        block = behavior.get(lang)
        if not isinstance(block, dict):
            errs.append(f"[{sid}] Missing BEHAVIOR_SUMMARY.{lang}")
            continue
        for field in ("entry", "stop_loss", "profit_lock"):
            txt = str(block.get(field) or "").strip()
            if len(txt) < 12:
                errs.append(f"[{sid}] BEHAVIOR_SUMMARY.{lang}.{field} too short or missing")

    errs.extend(_scan_generic_opsec(sid, source))
    return errs


def _scan_repo_opsec(repo_root: Path) -> list[str]:
    """Run generic structural OPSEC scan across the entire tracked package tree."""
    errs: list[str] = []
    allowed_suffixes = {".py", ".json", ".md", ".yml", ".yaml", ".sh", ".toml", ""}
    for p in sorted(repo_root.rglob("*")):
        if p.is_dir() or "__pycache__" in p.parts or ".git" in p.parts or p.suffix == ".pyc":
            continue
        if p.suffix not in allowed_suffixes:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        rel = str(p.relative_to(repo_root))
        errs.extend(_scan_generic_opsec(rel, text))
    return errs


def verify_catalog(catalog_path: Path = ROOT / "strategies" / "catalog.json") -> list[str]:
    errors: list[str] = []
    if not catalog_path.is_file():
        return [f"Missing catalog file: {catalog_path}"]
    raw_catalog = catalog_path.read_text(encoding="utf-8")
    errors.extend(_scan_repo_opsec(ROOT))

    data = json.loads(raw_catalog)
    entries: list[dict[str, Any]] = data.get("strategies") or []
    seen_ast: dict[str, str] = {}
    for entry in entries:
        sid = str(entry.get("strategy_id") or "")
        rel = str(entry.get("file") or "")
        p = catalog_path.parent / rel
        if not p.is_file():
            errors.append(f"[{sid}] Missing strategy file: {rel}")
            continue
        src = p.read_text(encoding="utf-8")
        viol = ast_preflight_check(src)
        if viol:
            errors.append(f"[{sid}] AST preflight failed: {'; '.join(viol)}")
            continue
        errors.extend(validate_schema_and_behavior(sid, src))
        ast_fp = canonical_ast_sha256(src)
        if ast_fp in seen_ast:
            errors.append(f"[{sid}] DUPLICATE_CANONICAL_AST: cosmetic clone of '{seen_ast[ast_fp]}' ({ast_fp[:18]})")
        else:
            seen_ast[ast_fp] = sid
        declared_ast = str(entry.get("canonical_ast_sha256") or "")
        if declared_ast and declared_ast != ast_fp:
            errors.append(f"[{sid}] canonical_ast_sha256 drift: declared={declared_ast[:18]} actual={ast_fp[:18]}")
        actual_sha = "sha256:" + hashlib.sha256(src.encode("utf-8")).hexdigest()
        declared_sha = str(entry.get("code_sha256") or "")
        if declared_sha and declared_sha != actual_sha:
            errors.append(f"[{sid}] code_sha256 drift: declared={declared_sha[:18]} actual={actual_sha[:18]}")
    return errors


if __name__ == "__main__":
    if "--print-hashes" in sys.argv:
        for fp in sorted((ROOT / "strategies").glob("*.py")):
            src = fp.read_text(encoding="utf-8")
            print(
                fp.name,
                "sha256:" + hashlib.sha256(src.encode("utf-8")).hexdigest(),
                canonical_ast_sha256(src),
            )
        sys.exit(0)
    errs = verify_catalog()
    if errs:
        for e in errs:
            print("FAIL:", e)
        sys.exit(1)
    print("[CATALOG-PR-GATE] PASS: All open-source MIT catalog strategies verified, schema-checked & AST-deduped.")
