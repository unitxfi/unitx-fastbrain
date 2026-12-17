"""Trusted Shell Orchestrator — Split-Zone persistent sandbox IPC, Survival Fastpath & 30s SIGTERM drain."""
from __future__ import annotations

import asyncio
import hashlib
import json
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from unitx_sdk.types import (
    AccountSnapshot,
    BrainSnapshot,
    DefiPoolSnapshot,
    Intent,
    PerpSnapshot,
    PositionSnapshot,
    UnitXContext,
)

from .brain_client import QuantBrainClient
from .config import FastBrainConfig
from .feed_bus import HostFeedBusClient
from .hl_client import HyperliquidClient, hl_order_receipt_ok
from .markout import MarkoutRecorder
from .risk_cage import IronRiskCage
from .sandbox_worker import PersistentSandboxRunner
from .shadow_runner import ShadowTwinRunner


class TrustedShell:
    """Split-Zone Trusted Shell: runs Survival Fastpath -> Sandbox tick -> 6-gate Iron Cage -> Shadow -> Provenance."""

    def __init__(self, cfg: FastBrainConfig, strategy_path: Path) -> None:
        self.cfg = cfg
        self.strategy_path = strategy_path
        self.cage = IronRiskCage(cfg)
        self.hl = HyperliquidClient(cfg)
        self.brain = QuantBrainClient(cfg)
        self.feed_bus = HostFeedBusClient(cfg.feed_bus_dir)
        self.markout = MarkoutRecorder(node_id=cfg.node_id)
        ipc_parent = Path(cfg.ipc_socket).parent if cfg.ipc_socket else None
        self.shadow = ShadowTwinRunner(
            shadow_path=cfg.shadow_strategy_path,
            report_dir=ipc_parent,
        )
        self.sandbox = PersistentSandboxRunner(
            strategy_path,
            timeout_ms=cfg.sandbox_timeout_ms,
            ipc_socket=cfg.ipc_socket,
            expect_sha256=cfg.expect_sha256,
            max_consecutive_timeouts=cfg.sandbox_max_consecutive_timeouts,
        )
        self._draining = False
        self._started_at = time.time()
        self._state: dict[str, Any] = {}
        self._price_hist: dict[str, list[tuple[int, float]]] = {}
        self._saved_usd_cum: float = 0.0
        self._last_brain = BrainSnapshot()
        self._last_brain_ts: int = 0
        self._last_defi_ts: int = 0
        self._cached_defi_rows: list[dict[str, Any]] = []
        self._last_rtt_ms: float = 0.0

    def request_graceful_drain(self) -> None:
        """Triggered on SIGTERM: stop new entries immediately, keep ALL native L1 stop orders intact."""
        self._draining = True

    def _read_context_and_signals(self, now_ms: int) -> tuple[str, list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Read read-only 3-slot context (`SOUL_PROFILE.md`, `LESSONS_LEARNED.json`) and live BYOS signals."""
        soul = ""
        lessons: list[dict[str, Any]] = []
        if self.cfg.context_dir:
            cdir = Path(self.cfg.context_dir)
            sp = cdir / "SOUL_PROFILE.md"
            if sp.is_file():
                try:
                    soul = sp.read_text(encoding="utf-8")[:16_384]
                except OSError:
                    pass
            lp = cdir / "LESSONS_LEARNED.json"
            if lp.is_file():
                try:
                    raw_l = json.loads(lp.read_text(encoding="utf-8"))
                    if isinstance(raw_l, list):
                        lessons = raw_l[-32:]
                    elif isinstance(raw_l, dict) and isinstance(raw_l.get("lessons"), list):
                        lessons = raw_l["lessons"][-32:]
                except Exception:
                    pass
        signals: dict[str, dict[str, Any]] = {}
        if self.cfg.ipc_socket:
            sig_file = Path(self.cfg.ipc_socket).parent / "signals.json"
            if sig_file.is_file():
                try:
                    raw_s = json.loads(sig_file.read_text(encoding="utf-8"))
                    now_s = now_ms / 1000.0
                    if isinstance(raw_s, dict):
                        for k, v in raw_s.items():
                            if isinstance(v, dict) and float(v.get("expires_at", 0)) > now_s:
                                signals[str(k).upper()] = v
                except Exception:
                    pass
        return soul, lessons, signals

    def _update_price_hist(self, mids: dict[str, float], now_ms: int) -> dict[str, PerpSnapshot]:
        out: dict[str, PerpSnapshot] = {}
        cutoff = now_ms - 20 * 60_000
        for sym, px in mids.items():
            hist = self._price_hist.setdefault(sym, [])
            hist.append((now_ms, px))
            hist[:] = [pt for pt in hist if pt[0] >= cutoff]
            p5 = next((p for ts, p in hist if now_ms - ts <= 5 * 60_000), px)
            p15 = hist[0][1] if hist else px
            chg5 = ((px - p5) / p5 * 100.0) if p5 > 0 else 0.0
            chg15 = ((px - p15) / p15 * 100.0) if p15 > 0 else 0.0
            out[sym] = PerpSnapshot(symbol=sym, mark_px=px, change_5m_pct=round(chg5, 4), change_15m_pct=round(chg15, 4))
        return out

    async def run_once(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        # 0. Detect zero-downtime strategy hot-reload signal (never touches L1 stops or Trusted Shell!)
        reloaded_sha = await self.sandbox.check_hot_reload_signal()
        if reloaded_sha:
            print(
                json.dumps(
                    {
                        "ts": int(time.time()),
                        "event": "hot_reload_applied",
                        "node_id": self.cfg.node_id,
                        "code_sha256": reloaded_sha,
                        "hl_l1_stops_preserved": True,
                    }
                ),
                flush=True,
            )

        # Prefer UnitX Edge O(1) shared host feed bus (1x upstream HL WS + Sensum + AV256);
        # gracefully fall back to direct HL HTTP for Local Box users.
        bus_snap = await self.feed_bus.read_snapshot()
        sensum_map = {}
        if bus_snap is not None:
            mids = {str(k).upper(): float(v) for k, v in (bus_snap.get("mids") or {}).items() if float(v) > 0}
            asset_idx = bus_snap.get("asset_index") or {}
            if isinstance(asset_idx, dict) and asset_idx:
                for sym, pair in asset_idx.items():
                    if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                        self.hl._asset_index[str(sym).upper()] = (int(pair[0]), int(pair[1]))
            sensum_map = HostFeedBusClient.parse_sensum_map(bus_snap)
            self._last_rtt_ms = float((bus_snap.get("bus") or {}).get("hl_ws_rtt_ms") or self._last_rtt_ms or 0.0)
        else:
            self._last_rtt_ms = await self.hl.measure_rtt_ms()
            mids = await self.hl.fetch_mids()
        perps = self._update_price_hist(mids, now_ms)

        positions: dict[str, PositionSnapshot] = {}
        equity_usd = 0.0
        total_notional = 0.0
        open_orders_by_coin: dict[str, list[dict[str, Any]]] = {}

        if self.cfg.wallet_address:
            try:
                ch_state, open_orders = await self.hl.fetch_account_state(self.cfg.wallet_address)
            except Exception:
                ch_state, open_orders = {}, []
            equity_usd = float(((ch_state.get("marginSummary") or {}).get("accountValue")) or 0.0)
            for oo in open_orders:
                c = str(oo.get("coin", "")).upper()
                open_orders_by_coin.setdefault(c, []).append(oo)
            for ap in ch_state.get("assetPositions") or []:
                p = ap.get("position") or {}
                szi = float(p.get("szi") or 0.0)
                if abs(szi) <= 1e-12:
                    continue
                coin = str(p.get("coin", "")).upper()
                entry = float(p.get("entryPx") or 0.0)
                mark = mids.get(coin, entry)
                side = "LONG" if szi > 0 else "SHORT"
                pnl_pct = (((mark - entry) / entry) if side == "LONG" else ((entry - mark) / entry)) * 100.0 if entry > 0 else 0.0
                stop_px = None
                for oo in open_orders_by_coin.get(coin, []):
                    if oo.get("reduceOnly") and oo.get("isTrigger"):
                        tpx = float(oo.get("triggerPx") or 0.0)
                        if tpx > 0:
                            stop_px = tpx
                notional = abs(szi) * mark
                total_notional += notional
                positions[coin] = PositionSnapshot(
                    coin=coin,
                    side=side,
                    size=abs(szi),
                    entry_px=entry,
                    mark_px=mark,
                    notional_usd=round(notional, 2),
                    unrealized_pnl_pct=round(pnl_pct, 4),
                    leverage=float((p.get("leverage") or {}).get("value") or 1.0),
                    stop_px=stop_px,
                )

        # 1. SURVIVAL FASTPATH (Trusted Shell only, bypasses sandbox): guarantee native L1 stop + monotonic ratchet
        stop_actions = 0
        for coin, pos in positions.items():
            plan = self.cage.compute_survival_stop_plan(pos, now_ms, wallet=self.cfg.wallet_address)
            if plan is None:
                continue
            old_stops = [
                (coin, int(oo["oid"]))
                for oo in open_orders_by_coin.get(coin, [])
                if oo.get("reduceOnly") and oo.get("isTrigger") and oo.get("oid")
            ]
            # Place replacement L1 stop BEFORE cancelling stale stops so position is NEVER left naked
            res = await self.hl.place_native_stop_order(coin, plan.close_is_buy, plan.size, plan.trigger_px, plan.cloid)
            stop_ok = hl_order_receipt_ok(res)
            if stop_ok and old_stops:
                await self.hl.cancel_orders(old_stops)
            if stop_ok:
                self._saved_usd_cum += plan.saved_usd_est
                stop_actions += 1
            await self.brain.record_provenance(
                {
                    "trace_id": f"tr_{uuid.uuid4().hex[:16]}",
                    "code_sha256": self.sandbox.code_sha256 or "sha256:survival_fastpath",
                    "input_snapshot_hash": "sha256:" + hashlib.sha256(f"{coin}:{pos.mark_px}:{pos.unrealized_pnl_pct}".encode()).hexdigest()[:32],
                    "guardrail_verdict": plan.reason,
                    "saved_usd": plan.saved_usd_est,
                    "venue": "HYPERLIQUID",
                    "symbol": coin,
                    "settlement_ref": plan.cloid,
                    "hl_rtt_ms": self._last_rtt_ms,
                    "metadata": {"trigger_px": plan.trigger_px, "dry_run": self.cfg.dry_run, "hl_status": res.get("status")},
                }
            )

        # 2. Periodic Quant-Brain check (L1 zero-token edge filter handles >=80% in <5ms)
        if now_ms - self._last_brain_ts >= 60_000:
            brain_res = await self.brain.decide(
                {
                    "node_id": self.cfg.node_id,
                    "symbols": list(positions.keys()) or ["BTC", "ETH", "SOL"],
                    "positions": [
                        {"coin": p.coin, "side": p.side, "unrealized_pnl_pct": p.unrealized_pnl_pct, "leverage": p.leverage}
                        for p in positions.values()
                    ],
                    "last_llm_eval_ts": self._last_brain_ts // 1000,
                }
            )
            self._last_brain_ts = now_ms
            self.cage.apply_brain_directive(brain_res, now_ms)
            self._last_brain = BrainSnapshot(
                action=str(brain_res.get("action", "HOLD")),
                tier=str(brain_res.get("tier", "EDGE_ZERO_TOKEN")),
                target_max_leverage=float(brain_res.get("target_max_leverage", self.cage.effective_max_leverage())),
                ratchet_trigger_bps=int(brain_res.get("ratchet_trigger_bps", 80)),
                pause_new_entries_mins=int(brain_res.get("pause_new_entries_mins", 0)),
                confidence=float(brain_res.get("confidence", 0.5)),
                headline=str(brain_res.get("headline_en", "")),
            )

        # 3. Skip new strategy intents if draining on SIGTERM
        approved_count = 0
        blocked_count = 0
        if not self._draining:
            if now_ms - self._last_defi_ts >= 60_000:
                fresh_defi = await self.brain.fetch_defi_overview()
                if fresh_defi:
                    self._cached_defi_rows = fresh_defi
                self._last_defi_ts = now_ms
            defi_rows = self._cached_defi_rows
            defi_pools = {
                f"{r.get('protocol')}:{r.get('chain')}:{r.get('asset')}": DefiPoolSnapshot(
                    protocol=str(r.get("protocol", "")),
                    chain=str(r.get("chain", "base")),
                    asset=str(r.get("asset", "USDC")),
                    contract_address=str(r.get("contract_address", "")),
                    supply_apy_pct=float(r.get("supply_apy_pct", 0.0)),
                    borrow_apy_pct=float(r.get("borrow_apy_pct", 0.0)),
                    utilization_pct=float(r.get("utilization_pct", 0.0)),
                    tvl_usd=float(r.get("tvl_usd", 0.0)),
                    peg_deviation_bps=float(r.get("peg_deviation_bps", 0.0)),
                    age_secs=int(r.get("age_secs", 0)),
                    data_fresh=bool(r.get("data_fresh", True)),
                )
                for r in defi_rows
            }
            soul_txt, lessons_list, custom_signals = self._read_context_and_signals(now_ms)
            acct = AccountSnapshot(
                equity_usd=equity_usd,
                total_notional_usd=total_notional,
                max_leverage_cap=self.cage.effective_max_leverage(),
                max_open_holdings=self.cfg.max_open_holdings,
                daily_fees_usd=self.cage.daily_fees_usd,
                daily_realized_pnl_usd=self.cage.daily_realized_pnl_usd,
            )
            ctx = UnitXContext(
                ts_ms=now_ms,
                account=acct,
                perps=perps,
                defi_pools=defi_pools,
                sensum_map=sensum_map,
                positions=positions,
                brain=self._last_brain,
                custom_signals=custom_signals,
                soul=soul_txt,
                lessons=lessons_list,
                state=self._state,
            )
            # Optional single-slot live 15bps shadow twin (strictly 0 real exchange orders)
            await self.shadow.step(ctx, equity_usd)
            intents, next_state, sb_err = await self.sandbox.invoke_tick(ctx)
            if sb_err and sb_err.startswith("E_SANDBOX_PAUSED_"):
                self._last_brain = BrainSnapshot(
                    action="PAUSE_NEW_ENTRIES",
                    tier="SANDBOX_GUILLOTINE_50MS",
                    target_max_leverage=self._last_brain.target_max_leverage,
                    ratchet_trigger_bps=self._last_brain.ratchet_trigger_bps,
                    pause_new_entries_mins=0,
                    confidence=1.0,
                    headline=f"Strategy auto-paused ({sb_err}); native HL L1 stops remain 100% active",
                )
            self._state = next_state
            snap_hash = "sha256:" + hashlib.sha256(json.dumps(ctx.to_wire_dict(), sort_keys=True).encode()).hexdigest()[:32]
            # Cumulative per-tick accounting so multiple intents in one tick cannot multiply-bypass leverage or max holdings
            working_positions = dict(positions)
            working_notional = total_notional
            for intent in intents[:16]:
                cur_acct = AccountSnapshot(
                    equity_usd=equity_usd,
                    daily_drawdown_pct=acct.daily_drawdown_pct,
                    total_notional_usd=working_notional,
                    max_leverage_cap=acct.max_leverage_cap,
                    max_open_holdings=acct.max_open_holdings,
                )
                verdict = self.cage.evaluate_intent(
                    intent, cur_acct, working_positions, now_ms, wallet=self.cfg.wallet_address
                )
                if verdict.approved:
                    approved_count += 1
                    coin_u = intent.coin.upper()
                    if intent.kind == "OPEN_PERP" and coin_u in mids:
                        await self.hl.sync_leverage(coin_u, verdict.adjusted_leverage)
                        px = mids[coin_u]
                        is_buy = intent.side == "LONG"
                        slip_px = px * (1.003 if is_buy else 0.997)
                        sz = verdict.adjusted_notional_usd / px
                        t_sig_us = now_ms * 1000
                        t_send_us = MarkoutRecorder.now_us()
                        res = await self.hl.submit_ioc_order(
                            coin_u, is_buy, sz, slip_px, False, verdict.cloid
                        )
                        t_fill_us = MarkoutRecorder.now_us()
                        if hl_order_receipt_ok(res):
                            fp = self.markout.record(
                                order_ref=verdict.cloid,
                                symbol=coin_u,
                                side=intent.side,
                                notional_usd=verdict.adjusted_notional_usd,
                                t_signal_us=t_sig_us,
                                t_send_us=t_send_us,
                                t_fill_us=t_fill_us,
                                mid_0=px,
                                mid_500ms=px,
                                mid_5s=px,
                                fill_px=px,
                                code_sha256=self.sandbox.code_sha256,
                            )
                            self._saved_usd_cum = round(self._saved_usd_cum + fp.slippage_saved_usd, 2)
                            self.cage.record_execution_fee(
                                verdict.adjusted_notional_usd * (self.cfg.est_taker_fee_bps / 10_000.0),
                                0.0,
                                now_ms,
                            )
                            working_notional += verdict.adjusted_notional_usd
                            stop_pct = max(0.4, min(self.cfg.hard_stop_pct, intent.hard_stop_pct or self.cfg.hard_stop_pct))
                            stop_px = px * (1.0 - stop_pct / 100.0) if is_buy else px * (1.0 + stop_pct / 100.0)
                            working_positions[coin_u] = PositionSnapshot(
                                coin=coin_u,
                                side=intent.side,
                                size=sz,
                                entry_px=px,
                                mark_px=px,
                                notional_usd=verdict.adjusted_notional_usd,
                                unrealized_pnl_pct=0.0,
                                leverage=verdict.adjusted_leverage,
                                stop_px=stop_px,
                            )
                            await self.hl.place_native_stop_order(
                                coin_u, not is_buy, sz, stop_px, f"{verdict.cloid[:26]}sl"
                            )
                    elif intent.kind == "CLOSE_PERP" and coin_u in working_positions and coin_u in mids:
                        pos = working_positions[coin_u]
                        px = mids[coin_u]
                        frac = max(0.05, min(1.0, float(intent.pct or 1.0)))
                        close_sz = abs(pos.size) * frac
                        close_is_buy = pos.side == "SHORT"
                        slip_px = px * (1.005 if close_is_buy else 0.995)
                        res = await self.hl.submit_ioc_order(
                            coin_u, close_is_buy, close_sz, slip_px, True, verdict.cloid
                        )
                        if hl_order_receipt_ok(res):
                            if frac >= 0.999:
                                working_notional = max(0.0, working_notional - pos.notional_usd)
                                working_positions.pop(coin_u, None)
                            else:
                                rem_notional = pos.notional_usd * (1.0 - frac)
                                working_notional = max(0.0, working_notional - pos.notional_usd * frac)
                                working_positions[coin_u] = PositionSnapshot(
                                    coin=pos.coin,
                                    side=pos.side,
                                    size=pos.size * (1.0 - frac),
                                    entry_px=pos.entry_px,
                                    mark_px=pos.mark_px,
                                    notional_usd=rem_notional,
                                    unrealized_pnl_pct=pos.unrealized_pnl_pct,
                                    leverage=pos.leverage,
                                    stop_px=pos.stop_px,
                                )
                    elif intent.kind == "TIGHTEN_STOP" and coin_u in working_positions and coin_u in mids:
                        pos = working_positions[coin_u]
                        px = mids[coin_u]
                        st_pct = max(0.3, min(self.cfg.hard_stop_pct, float(intent.hard_stop_pct or self.cfg.hard_stop_pct)))
                        is_long = pos.side == "LONG"
                        cand_stop = px * (1.0 - st_pct / 100.0) if is_long else px * (1.0 + st_pct / 100.0)
                        # Strictly monotonic tightening: never loosen an existing protective stop
                        tighter = (
                            pos.stop_px is None
                            or (is_long and cand_stop > pos.stop_px)
                            or ((not is_long) and cand_stop < pos.stop_px)
                        )
                        if tighter:
                            old_stops = [
                                (coin_u, int(oo["oid"]))
                                for oo in open_orders_by_coin.get(coin_u, [])
                                if oo.get("reduceOnly") and oo.get("isTrigger") and oo.get("oid")
                            ]
                            res = await self.hl.place_native_stop_order(
                                coin_u, not is_long, abs(pos.size), cand_stop, verdict.cloid
                            )
                            if hl_order_receipt_ok(res):
                                if old_stops:
                                    await self.hl.cancel_orders(old_stops)
                                working_positions[coin_u] = PositionSnapshot(
                                    coin=pos.coin,
                                    side=pos.side,
                                    size=pos.size,
                                    entry_px=pos.entry_px,
                                    mark_px=pos.mark_px,
                                    notional_usd=pos.notional_usd,
                                    unrealized_pnl_pct=pos.unrealized_pnl_pct,
                                    leverage=pos.leverage,
                                    stop_px=cand_stop,
                                )
                else:
                    blocked_count += 1
                await self.brain.record_provenance(
                    {
                        "trace_id": f"tr_{uuid.uuid4().hex[:16]}",
                        "code_sha256": self.sandbox.code_sha256,
                        "input_snapshot_hash": snap_hash,
                        "guardrail_verdict": verdict.code,
                        "saved_usd": 0.0,
                        "venue": "HYPERLIQUID" if "PERP" in intent.kind else "DEFI",
                        "symbol": intent.coin or intent.asset,
                        "settlement_ref": verdict.cloid,
                        "hl_rtt_ms": self._last_rtt_ms,
                        "metadata": {"reason": verdict.reason, "intent_kind": intent.kind, "sandbox_err": sb_err},
                    }
                )

        # 4. Sanitized heartbeat (declares execution_owner lease to prevent legacy cloud collision)
        await self.brain.send_heartbeat(
            {
                "node_id": self.cfg.node_id,
                "region": self.cfg.region,
                "strategy_id": self.cfg.strategy_id,
                "code_sha256": self.sandbox.code_sha256,
                "hl_rtt_ms": self._last_rtt_ms,
                "uptime_secs": int(time.time() - self._started_at),
                "saved_usd_cum": round(self._saved_usd_cum, 2),
                "last_decision_headline_en": self._last_brain.headline,
                "status": "DRAINING" if self._draining else "RUNNING",
            }
        )
        return {
            "ok": True,
            "rtt_ms": self._last_rtt_ms,
            "feed_source": self.feed_bus.last_source,
            "positions": len(positions),
            "stop_actions": stop_actions,
            "approved": approved_count,
            "blocked": blocked_count,
            "sandbox_paused": self.sandbox.paused,
            "sandbox_timeouts": self.sandbox.total_timeouts,
            "draining": self._draining,
        }

    async def run_forever(self) -> None:
        code_sha = await self.sandbox.start()
        print(
            json.dumps(
                {
                    "ts": int(time.time()),
                    "event": "boot",
                    "node_id": self.cfg.node_id,
                    "region": self.cfg.region,
                    "code_sha256": code_sha,
                    "dry_run": self.cfg.dry_run,
                    "split_zone_ipc": bool(self.cfg.ipc_socket),
                }
            ),
            flush=True,
        )
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.request_graceful_drain)
            except NotImplementedError:
                pass
        try:
            while not self._draining:
                try:
                    tick_res = await self.run_once()
                    print(
                        json.dumps(
                            {
                                "ts": int(time.time()),
                                "event": "tick",
                                "node_id": self.cfg.node_id,
                                "region": self.cfg.region,
                                "code_sha256": self.sandbox.code_sha256,
                                **tick_res,
                            }
                        ),
                        flush=True,
                    )
                except Exception as exc:
                    print(
                        json.dumps(
                            {
                                "ts": int(time.time()),
                                "event": "tick_error",
                                "node_id": self.cfg.node_id,
                                "error": f"{type(exc).__name__}: {str(exc)[:180]}",
                            }
                        ),
                        flush=True,
                    )
                await asyncio.sleep(self.cfg.tick_interval_secs)
            # Final drain tick: keep all L1 stops intact, emit final DRAINING heartbeat
            await asyncio.wait_for(self.run_once(), timeout=30.0)
        finally:
            await self.sandbox.stop()
            await self.hl.aclose()
            await self.brain.aclose()
