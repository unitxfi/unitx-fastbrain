"""Untrusted Sandbox Worker — AST pre-flight check, code_sha256, and persistent JSON-RPC loop.

Designed to run inside hardened isolated container + --network=none + --read-only + 128MB RAM.
Zero private keys, zero network stack, pure deterministic on_tick(ctx) -> list[Intent].
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import inspect
import json
import os
import signal
import stat
import sys
from pathlib import Path
from typing import Any, Callable

# Ensure unitx_sdk is importable both locally and inside /sandbox container
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent):
    if str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from unitx_sdk.types import Intent, UnitXContext  # noqa: E402

ALLOWED_IMPORT_ROOTS: frozenset[str] = frozenset(
    {
        "__future__",
        "collections",
        "dataclasses",
        "decimal",
        "functools",
        "itertools",
        "json",
        "math",
        "numpy",
        "statistics",
        "typing",
        "unitx_sdk",
    }
)

FORBIDDEN_CALLS: frozenset[str] = frozenset(
    {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"}
)

FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {"__subclasses__", "__globals__", "__builtins__", "__code__", "__closure__", "system", "popen"}
)

MAX_IPC_LINE_BYTES = 1_048_576
MAX_INTENTS_PER_TICK = 16


def _reject_nonfinite_json(tok: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {tok}")


def _verify_unix_socket_safe(socket_path: str) -> None:
    """Reject symlinks and non-socket files before connecting to untrusted IPC path (P0-7)."""
    st = os.lstat(socket_path)
    if stat.S_ISLNK(st.st_mode):
        raise PermissionError(f"Refusing symlink IPC path: {socket_path}")
    if not stat.S_ISSOCK(st.st_mode):
        raise PermissionError(f"IPC path is not a Unix domain socket: {socket_path}")


def compute_code_sha256(source: str) -> str:
    return "sha256:" + hashlib.sha256(source.encode("utf-8")).hexdigest()


def ast_preflight_check(source: str) -> list[str]:
    """Fast static hygiene check (first gate; real security boundary is isolated-sandbox + --network=none)."""
    violations: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"SyntaxError line {exc.lineno}: {exc.msg}"]

    has_on_tick = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "on_tick":
            has_on_tick = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORT_ROOTS:
                    violations.append(f"Disallowed import '{alias.name}' (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod not in ALLOWED_IMPORT_ROOTS:
                violations.append(f"Disallowed import from '{node.module}' (line {node.lineno})")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                violations.append(f"Forbidden builtin call '{node.func.id}()' (line {node.lineno})")
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTRS:
                violations.append(f"Forbidden attribute access '.{node.attr}' (line {node.lineno})")

    if not has_on_tick:
        violations.append("Missing required entrypoint function: on_tick(ctx: UnitXContext) -> list[Intent]")
    return violations


def load_strategy_callable(source: str) -> tuple[str, Callable[[UnitXContext], Any]]:
    violations = ast_preflight_check(source)
    if violations:
        raise ValueError("AST pre-flight rejected strategy: " + "; ".join(violations))

    code_hash = compute_code_sha256(source)
    safe_builtins = {
        k: __builtins__[k] if isinstance(__builtins__, dict) else getattr(__builtins__, k)
        for k in (
            "abs", "all", "any", "bool", "dict", "enumerate", "float", "int",
            "isinstance", "len", "list", "max", "min", "range", "round",
            "set", "sorted", "str", "sum", "tuple", "zip", "None", "True", "False",
            "ValueError", "KeyError", "TypeError",
        )
        if (k in __builtins__ if isinstance(__builtins__, dict) else hasattr(__builtins__, k))
    }

    def _safe_import(name: str, globals_: Any = None, locals_: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        root = name.split(".")[0]
        if root not in ALLOWED_IMPORT_ROOTS:
            raise ImportError(f"Sandbox blocked import '{name}'")
        return __import__(name, globals_, locals_, fromlist, level)

    safe_builtins["__import__"] = _safe_import
    ns: dict[str, Any] = {"__builtins__": safe_builtins, "__name__": "user_strategy"}
    exec(compile(source, "<user_strategy>", "exec"), ns)  # noqa: S102
    fn = ns.get("on_tick")
    if not callable(fn):
        raise ValueError("Strategy does not define callable on_tick(ctx)")
    return code_hash, fn


class _SandboxTickTimeout(TimeoutError):
    pass


def _alarm_handler(_signum: int, _frame: Any) -> None:
    raise _SandboxTickTimeout("E_SANDBOX_TIMEOUT")


async def evaluate_once(
    fn: Callable[[UnitXContext], Any],
    ctx: UnitXContext,
    timeout_ms: int = 50,
) -> list[dict[str, Any]]:
    use_itimer = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM") and timeout_ms > 0
    prev_handler = None
    if use_itimer:
        prev_handler = signal.signal(signal.SIGALRM, _alarm_handler)
        signal.setitimer(signal.ITIMER_REAL, max(0.01, timeout_ms / 1000.0))
    try:
        out = fn(ctx)
        if inspect.isawaitable(out):
            out = await out
    finally:
        if use_itimer:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            if prev_handler is not None:
                signal.signal(signal.SIGALRM, prev_handler)
    if not out:
        return []
    if not isinstance(out, (list, tuple)):
        raise TypeError("on_tick(ctx) must return list[Intent]")
    serialized: list[dict[str, Any]] = []
    for item in out[:16]:
        if isinstance(item, Intent):
            serialized.append(item.to_dict())
        elif isinstance(item, dict):
            serialized.append(Intent.from_dict(item).to_dict())
        else:
            raise TypeError(f"Unsupported intent item type: {type(item).__name__}")
    return serialized


class PersistentSandboxRunner:
    """Manages a warm persistent sandbox worker over Split-Zone Unix socket or stdio JSON-RPC (<1ms/tick)."""

    def __init__(
        self,
        strategy_path: Path,
        timeout_ms: int = 50,
        ipc_socket: str = "",
        expect_sha256: str = "",
        max_consecutive_timeouts: int = 5,
    ) -> None:
        self.strategy_path = strategy_path
        self.timeout_ms = max(10, int(timeout_ms))
        self.timeout_secs = max(0.01, self.timeout_ms / 1000.0)
        self.max_consecutive_timeouts = max(1, int(max_consecutive_timeouts))
        self.ipc_socket = ipc_socket.strip()
        self.expect_sha256 = expect_sha256.strip()
        self.code_sha256: str = self.expect_sha256
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self.consecutive_timeouts: int = 0
        self.total_timeouts: int = 0
        self.frozen: bool = False

    @property
    def paused(self) -> bool:
        return self.frozen

    async def check_hot_reload_signal(self) -> str | None:
        """Detect atomic `active_sha256` swap from UnitX Edge host agent and reconnect without restarting Trusted Shell."""
        if not self.ipc_socket:
            return None
        sig_path = Path(self.ipc_socket).parent / "active_sha256"
        if not sig_path.is_file():
            return None
        try:
            target_sha = sig_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not target_sha or target_sha == self.code_sha256:
            return None
        # Switch expected SHA-256, clear any prior timeout pause, and reconnect to refreshed isolated-sandbox sandbox
        self.expect_sha256 = target_sha
        self.frozen = False
        self.consecutive_timeouts = 0
        await self.stop()
        await self.start(max_attempts=25)
        return self.code_sha256

    async def start(self, max_attempts: int = 60) -> str:
        if self.ipc_socket:
            # Split-Zone mode: connect to sibling isolated-sandbox (--network=none) sandbox container over Unix socket
            last_err: Exception | None = None
            for _ in range(max(1, max_attempts)):
                reader: asyncio.StreamReader | None = None
                writer: asyncio.StreamWriter | None = None
                try:
                    _verify_unix_socket_safe(self.ipc_socket)
                    reader, writer = await asyncio.open_unix_connection(self.ipc_socket, limit=MAX_IPC_LINE_BYTES)
                    ready_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                    ready = json.loads(ready_line.decode("utf-8"), parse_constant=_reject_nonfinite_json)
                    if not ready.get("ready"):
                        raise RuntimeError(f"Split-Zone sandbox failed startup: {ready}")
                    got_sha = str(ready.get("code_sha256") or "")
                    if self.expect_sha256 and got_sha != self.expect_sha256:
                        raise RuntimeError(f"Sandbox code_sha256 mismatch: expected {self.expect_sha256}, got {got_sha}")
                    self._reader = reader
                    self._writer = writer
                    self.code_sha256 = got_sha
                    return self.code_sha256
                except Exception as exc:
                    last_err = exc
                    if writer is not None:
                        try:
                            writer.close()
                            await writer.wait_closed()
                        except Exception:
                            pass
                    await asyncio.sleep(0.15)
            raise RuntimeError(f"Unable to connect to Split-Zone sandbox IPC {self.ipc_socket}: {last_err}")

        src = self.strategy_path.read_text(encoding="utf-8")
        violations = ast_preflight_check(src)
        if violations:
            raise ValueError("Strategy failed AST hygiene: " + "; ".join(violations))
        self.code_sha256 = compute_code_sha256(src)
        if self.expect_sha256 and self.code_sha256 != self.expect_sha256:
            raise ValueError(f"Strategy SHA-256 mismatch: expected {self.expect_sha256}, got {self.code_sha256}")
        worker_script = Path(__file__).resolve()
        # Clean minimal environment: ZERO private keys, ZERO API keys passed to Untrusted Sandbox
        clean_env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(worker_script),
            str(self.strategy_path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_IPC_LINE_BYTES,
            env=clean_env,
        )
        assert self._proc.stdout is not None
        ready_line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=3.0)
        ready = json.loads(ready_line.decode("utf-8"), parse_constant=_reject_nonfinite_json)
        if not ready.get("ready"):
            raise RuntimeError(f"Sandbox worker failed startup: {ready}")
        return self.code_sha256

    async def invoke_tick(self, ctx: UnitXContext) -> tuple[list[Intent], dict[str, Any], str | None]:
        if self.frozen:
            return [], ctx.state, "E_SANDBOX_FROZEN"
        payload = (json.dumps({"ctx": ctx.to_wire_dict()}) + "\n").encode("utf-8")
        try:
            if self.ipc_socket:
                if self._writer is None or self._reader is None or self._writer.is_closing():
                    # Quick 3-attempt reconnect (<=0.5s) so survival stop-loss fastpath is NEVER stalled
                    await self.start(max_attempts=3)
                assert self._writer is not None and self._reader is not None
                self._writer.write(payload)
                await self._writer.drain()
                raw = await asyncio.wait_for(self._reader.readline(), timeout=self.timeout_secs + 0.035)
            else:
                if self._proc is None or self._proc.returncode is not None:
                    await self.start(max_attempts=1)
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                self._proc.stdin.write(payload)
                await self._proc.stdin.drain()
                raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=self.timeout_secs + 0.035)
        except asyncio.TimeoutError:
            self.consecutive_timeouts += 1
            self.total_timeouts += 1
            await self.stop()
            if self.consecutive_timeouts >= self.max_consecutive_timeouts:
                self.frozen = True
                return [], ctx.state, f"E_SANDBOX_PAUSED_TIMEOUT_{self.max_consecutive_timeouts}X"
            return [], ctx.state, f"E_SANDBOX_TIMEOUT_{self.timeout_ms}MS"
        except Exception as exc:
            self.consecutive_timeouts += 1
            await self.stop()
            if self.consecutive_timeouts >= self.max_consecutive_timeouts:
                self.frozen = True
                return [], ctx.state, f"E_SANDBOX_PAUSED_IPC_{self.max_consecutive_timeouts}X"
            return [], ctx.state, f"E_SANDBOX_IPC_ERROR:{type(exc).__name__}"

        if not raw:
            await self.stop()
            return [], ctx.state, "E_SANDBOX_EOF"

        try:
            resp = json.loads(raw.decode("utf-8"), parse_constant=_reject_nonfinite_json)
        except Exception as exc:
            await self.stop()
            return [], ctx.state, f"E_SANDBOX_BAD_JSON:{type(exc).__name__}"
        if not resp.get("ok"):
            if resp.get("timed_out"):
                self.consecutive_timeouts += 1
                self.total_timeouts += 1
                if self.consecutive_timeouts >= self.max_consecutive_timeouts:
                    self.frozen = True
                    return [], ctx.state, f"E_SANDBOX_PAUSED_TIMEOUT_{self.max_consecutive_timeouts}X"
                return [], ctx.state, f"E_SANDBOX_TIMEOUT_{self.timeout_ms}MS"
            return [], ctx.state, str(resp.get("error") or "E_SANDBOX_ERROR")
        self.consecutive_timeouts = 0
        raw_intents = list(resp.get("intents") or [])[:MAX_INTENTS_PER_TICK]
        intents = [Intent.from_dict(x) for x in raw_intents]
        return intents, dict(resp.get("state") or {}), None

    async def stop(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
        self._writer = None
        self._reader = None
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.kill()
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except Exception:
                pass
        self._proc = None


async def _serve_stdio(strategy_path: str, timeout_ms: int = 50) -> None:
    source = Path(strategy_path).read_text(encoding="utf-8")
    code_hash, fn = load_strategy_callable(source)
    sys.stdout.write(json.dumps({"ready": True, "code_sha256": code_hash}) + "\n")
    sys.stdout.flush()

    for raw_line in sys.stdin:
        if len(raw_line.encode("utf-8")) > MAX_IPC_LINE_BYTES:
            resp = {"ok": False, "error": "E_IPC_PAYLOAD_TOO_LARGE", "intents": []}
        else:
            try:
                req = json.loads(raw_line)
                ctx = UnitXContext.from_wire_dict(req.get("ctx") or {})
                intents = await evaluate_once(fn, ctx, timeout_ms=timeout_ms)
                resp = {"ok": True, "code_sha256": code_hash, "intents": intents, "state": ctx.state}
            except _SandboxTickTimeout:
                resp = {"ok": False, "timed_out": True, "error": f"E_SANDBOX_TIMEOUT_{timeout_ms}MS", "intents": []}
            except Exception as exc:
                resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "intents": []}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


def _resolve_strategy_path(raw: str) -> Path:
    p = Path(raw)
    if p.is_file():
        return p
    for base in (Path("/run/unitx-strategy"), Path("/sandbox/strategies"), Path("/app/strategies"), _HERE.parent / "strategies"):
        for cand in (base / raw, base / f"{raw}.py", base / "strategy.py"):
            if cand.is_file():
                return cand
    raise FileNotFoundError(f"Strategy file not found: {raw}")


async def _serve_unix_socket(
    strategy_arg: str,
    socket_path: str,
    expect_sha256: str = "",
    timeout_ms: int = 50,
) -> None:
    import os
    source = _resolve_strategy_path(strategy_arg).read_text(encoding="utf-8")
    code_hash, fn = load_strategy_callable(source)
    if expect_sha256 and code_hash != expect_sha256:
        raise ValueError(f"code_sha256 mismatch: expected {expect_sha256}, got {code_hash}")
    sock = Path(socket_path)
    if sock.exists():
        sock.unlink()

    async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal code_hash, fn
        try:
            writer.write((json.dumps({"ready": True, "code_sha256": code_hash}) + "\n").encode("utf-8"))
            await writer.drain()
            while True:
                raw_bytes = await reader.readline()
                if not raw_bytes:
                    break
                if len(raw_bytes) > MAX_IPC_LINE_BYTES:
                    resp = {"ok": False, "error": "E_IPC_PAYLOAD_TOO_LARGE", "intents": []}
                else:
                    try:
                        req = json.loads(raw_bytes.decode("utf-8"))
                        if str(req.get("op") or "").lower() == "reload":
                            new_src = _resolve_strategy_path(str(req.get("strategy") or strategy_arg)).read_text(encoding="utf-8")
                            new_hash, new_fn = load_strategy_callable(new_src)
                            exp = str(req.get("expect_sha256") or "").strip()
                            if exp and new_hash != exp:
                                raise ValueError(f"code_sha256 mismatch: expected {exp}, got {new_hash}")
                            code_hash, fn = new_hash, new_fn
                            resp = {"ok": True, "reloaded": True, "code_sha256": code_hash}
                        else:
                            ctx = UnitXContext.from_wire_dict(req.get("ctx") or {})
                            intents = await evaluate_once(fn, ctx, timeout_ms=timeout_ms)
                            resp = {"ok": True, "code_sha256": code_hash, "intents": intents, "state": ctx.state}
                    except _SandboxTickTimeout:
                        resp = {"ok": False, "timed_out": True, "error": f"E_SANDBOX_TIMEOUT_{timeout_ms}MS", "intents": []}
                    except Exception as exc:
                        resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "intents": []}
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_unix_server(_handle_client, path=str(sock), limit=MAX_IPC_LINE_BYTES)
    try:
        os.chmod(str(sock), 0o660)
    except OSError:
        pass
    sys.stdout.write(json.dumps({"sandbox_listening": str(sock), "code_sha256": code_hash}) + "\n")
    sys.stdout.flush()
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    import argparse

    if len(sys.argv) == 2 and not sys.argv[1].startswith("-"):
        asyncio.run(_serve_stdio(sys.argv[1]))
    else:
        ap = argparse.ArgumentParser(description="UnitX Split-Zone Untrusted Sandbox Worker")
        ap.add_argument("--strategy", required=True)
        ap.add_argument("--ipc-socket", default="")
        ap.add_argument("--expect-sha256", default="")
        ap.add_argument("--tick-timeout-ms", type=int, default=50)
        ns_args = ap.parse_args()
        if ns_args.ipc_socket:
            asyncio.run(
                _serve_unix_socket(
                    ns_args.strategy,
                    ns_args.ipc_socket,
                    ns_args.expect_sha256,
                    timeout_ms=max(10, min(2000, ns_args.tick_timeout_ms)),
                )
            )
        else:
            asyncio.run(_serve_stdio(str(_resolve_strategy_path(ns_args.strategy)), timeout_ms=max(10, min(2000, ns_args.tick_timeout_ms))))
