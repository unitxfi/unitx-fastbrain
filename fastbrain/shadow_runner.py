"""Single-Slot Live 15bps Shadow Twin Runner (`MEMO-2026-016`).

Runs an optional candidate `shadow_strategy.py` alongside the primary live strategy inside
the exact same UnitX Edge slot on the exact same live market tick:
  - ZERO exchange orders ever sent (`real_orders == 0`, physically cannot touch `hl_client`)
  - Mandatory 15 bps round-trip friction enforced on every simulated entry & exit
  - Tracks live net PnL %, max drawdown %, trade count, and writes an atomic comparison JSON
    to `/run/unitx-ipc/shadow_report.json` for daily AI reflection & hot-reload promotion.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any

from unitx_sdk.types import AccountSnapshot, PositionSnapshot, UnitXContext

from .sandbox_worker import evaluate_once, load_strategy_callable

SHADOW_FEE_BPS = 15.0


class ShadowTwinRunner:
    """Zero-order live 15bps shadow evaluator comparing candidate strategy vs primary."""

    def __init__(
        self,
        shadow_path: str = "",
        report_dir: Path | None = None,
        initial_equity_usd: float = 1000.0,
        fee_bps: float = SHADOW_FEE_BPS,
    ) -> None:
        self.shadow_path = Path(shadow_path.strip()) if shadow_path.strip() else None
        self.report_dir = report_dir
        self.fee_bps = max(15.0, float(fee_bps))
        self.initial_equity = max(100.0, float(initial_equity_usd))
        self.equity = self.initial_equity
        self.peak_equity = self.initial_equity
        self.max_dd_pct = 0.0
        self.trades_executed = 0
        self.real_orders = 0
        self.code_sha256 = ""
        self._fn: Any = None
        self._state: dict[str, Any] = {}
        self._positions: dict[str, PositionSnapshot] = {}
        self._last_mtime: float = 0.0
        self._last_err: str = ""

    def _reload_if_changed(self) -> bool:
        if self.shadow_path is None or not self.shadow_path.is_file():
            self._fn = None
            return False
        try:
            st = self.shadow_path.stat()
            if self._fn is not None and st.st_mtime == self._last_mtime:
                return True
            src = self.shadow_path.read_text(encoding="utf-8")
            sha, fn = load_strategy_callable(src)
            if sha != self.code_sha256:
                # Fresh candidate resets paper equity baseline
                self.equity = self.initial_equity
                self.peak_equity = self.initial_equity
                self.max_dd_pct = 0.0
                self.trades_executed = 0
                self._positions.clear()
                self._state.clear()
            self.code_sha256 = sha
            self._fn = fn
            self._last_mtime = st.st_mtime
            self._last_err = ""
            return True
        except Exception as exc:
            self._fn = None
            self._last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
            return False

    async def step(self, primary_ctx: UnitXContext, primary_equity_usd: float) -> dict[str, Any] | None:
        """Evaluate shadow strategy on live tick with 15bps friction; guaranteed 0 real orders."""
        if not self._reload_if_changed() or self._fn is None:
            return None

        # Mark-to-market simulated shadow positions
        unrealized = 0.0
        updated_pos: dict[str, PositionSnapshot] = {}
        for coin, pos in self._positions.items():
            perp = primary_ctx.perps.get(coin)
            mark = perp.mark_px if perp and perp.mark_px > 0 else pos.mark_px
            pnl_pct = (
                ((mark - pos.entry_px) / pos.entry_px) if pos.side == "LONG" else ((pos.entry_px - mark) / pos.entry_px)
            ) * 100.0
            unrealized += pos.notional_usd * (pnl_pct / 100.0)
            updated_pos[coin] = PositionSnapshot(
                coin=pos.coin,
                side=pos.side,
                size=pos.size,
                entry_px=pos.entry_px,
                mark_px=mark,
                notional_usd=pos.notional_usd,
                unrealized_pnl_pct=round(pnl_pct, 4),
                leverage=pos.leverage,
                stop_px=pos.stop_px,
            )
        self._positions = updated_pos
        mtm_equity = max(1.0, self.equity + unrealized)
        self.peak_equity = max(self.peak_equity, mtm_equity)
        dd_pct = ((self.peak_equity - mtm_equity) / self.peak_equity) * 100.0 if self.peak_equity > 0 else 0.0
        self.max_dd_pct = max(self.max_dd_pct, dd_pct)

        shadow_ctx = UnitXContext(
            ts_ms=primary_ctx.ts_ms,
            account=AccountSnapshot(
                equity_usd=round(mtm_equity, 2),
                daily_drawdown_pct=round(-dd_pct, 4),
                total_notional_usd=sum(p.notional_usd for p in self._positions.values()),
                max_leverage_cap=primary_ctx.account.max_leverage_cap,
                max_open_holdings=primary_ctx.account.max_open_holdings,
            ),
            perps=primary_ctx.perps,
            defi_pools=primary_ctx.defi_pools,
            sensum_map=primary_ctx.sensum_map,
            tail_map=primary_ctx.tail_map,
            positions=dict(self._positions),
            brain=primary_ctx.brain,
            custom_signals=primary_ctx.custom_signals,
            soul=primary_ctx.soul,
            lessons=primary_ctx.lessons,
            state=self._state,
        )

        try:
            intents = await evaluate_once(self._fn, shadow_ctx, timeout_ms=50)
            self._state = shadow_ctx.state
        except Exception as exc:
            self._last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
            intents = []

        fee_frac = self.fee_bps / 10_000.0
        for raw in intents[:8]:
            kind = str(raw.get("kind", "")).upper()
            coin = str(raw.get("coin", "")).upper()
            perp = primary_ctx.perps.get(coin)
            if not perp or perp.mark_px <= 0:
                continue
            if kind == "OPEN_PERP" and coin not in self._positions:
                notional = min(float(raw.get("notional_usd") or 0.0), mtm_equity * primary_ctx.account.max_leverage_cap)
                if notional >= 10.0:
                    side = "SHORT" if str(raw.get("side", "")).upper() == "SHORT" else "LONG"
                    self.equity -= notional * fee_frac
                    self._positions[coin] = PositionSnapshot(
                        coin=coin,
                        side=side,
                        size=notional / perp.mark_px,
                        entry_px=perp.mark_px,
                        mark_px=perp.mark_px,
                        notional_usd=notional,
                        unrealized_pnl_pct=0.0,
                        leverage=float(raw.get("max_leverage") or 2.0),
                    )
                    self.trades_executed += 1
            elif kind == "CLOSE_PERP" and coin in self._positions:
                pos = self._positions.pop(coin)
                pnl_frac = (
                    (perp.mark_px - pos.entry_px) / pos.entry_px
                    if pos.side == "LONG"
                    else (pos.entry_px - perp.mark_px) / pos.entry_px
                )
                self.equity += pos.notional_usd * pnl_frac - (pos.notional_usd * fee_frac)
                self.trades_executed += 1

        post_mtm = max(1.0, self.equity + sum(p.notional_usd * (p.unrealized_pnl_pct / 100.0) for p in self._positions.values()))
        self.peak_equity = max(self.peak_equity, post_mtm)
        dd_pct = ((self.peak_equity - post_mtm) / self.peak_equity) * 100.0 if self.peak_equity > 0 else 0.0
        self.max_dd_pct = max(self.max_dd_pct, dd_pct)
        net_pnl_pct = ((post_mtm - self.initial_equity) / self.initial_equity) * 100.0
        report = {
            "active": True,
            "shadow_code_sha256": self.code_sha256,
            "real_orders": 0,
            "fee_bps_enforced": self.fee_bps,
            "shadow_equity_usd": round(post_mtm, 2),
            "shadow_net_pnl_pct": round(net_pnl_pct, 4),
            "shadow_max_dd_pct": round(-self.max_dd_pct, 4),
            "shadow_trades": self.trades_executed,
            "shadow_open_positions": len(self._positions),
            "primary_equity_usd": round(primary_equity_usd, 2),
            "last_error": self._last_err,
            "updated_at": int(time.time()),
        }
        if self.report_dir is not None and self.report_dir.is_dir():
            try:
                tmp = self.report_dir / ".shadow_report.json.tmp"
                tmp.write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp, self.report_dir / "shadow_report.json")
            except OSError:
                pass
        return report
