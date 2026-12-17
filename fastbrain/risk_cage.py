"""Iron Risk Cage (Trusted Shell) — 5-gate non-bypassable intent auditor & monotonic ratchet."""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any

from unitx_sdk.types import AccountSnapshot, Intent, PositionSnapshot

from .config import BLUECHIP_DEFI_CONTRACTS, FastBrainConfig, TOP20_LIQUID_PERPS


@dataclass(frozen=True)
class GuardrailVerdict:
    approved: bool
    code: str
    reason: str
    cloid: str = ""
    adjusted_notional_usd: float = 0.0
    adjusted_leverage: float = 0.0


@dataclass(frozen=True)
class StopOrderPlan:
    coin: str
    side: str              # "LONG" or "SHORT" position being protected
    close_is_buy: bool     # True to close SHORT, False to close LONG
    size: float
    trigger_px: float
    reason: str
    cloid: str
    saved_usd_est: float = 0.0


def deterministic_cloid(wallet: str, coin: str, action: str, bucket_ts: int) -> str:
    """Generate 128-bit Hyperliquid-compatible hex cloid (`0x` + 32 hex chars) for idempotency."""
    raw = f"{wallet.lower()}:{coin.upper()}:{action.upper()}:{bucket_ts}".encode("utf-8")
    return "0x" + hashlib.sha256(raw).hexdigest()[:32]


@dataclass
class IronRiskCage:
    cfg: FastBrainConfig
    _recent_intent_ts: list[int] = field(default_factory=list)
    _seen_cloids: set[str] = field(default_factory=set)
    halted_reason: str | None = None
    dynamic_max_leverage: float | None = None
    dynamic_ratchet_stage1_pct: float | None = None
    pause_new_entries_until_ms: int = 0
    _fee_utc_day: int = 0
    daily_fees_usd: float = 0.0
    daily_realized_pnl_usd: float = 0.0

    def _roll_utc_day_if_needed(self, now_ms: int) -> None:
        day = now_ms // 86_400_000
        if day != self._fee_utc_day:
            self._fee_utc_day = day
            self.daily_fees_usd = 0.0
            self.daily_realized_pnl_usd = 0.0

    def record_execution_fee(self, fee_usd: float, realized_pnl_usd: float = 0.0, now_ms: int = 0) -> None:
        """Track daily UTC fee burn & realized profit for Line-6 anti-churn hardware lock."""
        if now_ms > 0:
            self._roll_utc_day_if_needed(now_ms)
        if math.isfinite(fee_usd) and fee_usd > 0:
            self.daily_fees_usd += fee_usd
        if math.isfinite(realized_pnl_usd):
            self.daily_realized_pnl_usd += realized_pnl_usd

    def effective_max_leverage(self) -> float:
        base = self.cfg.max_leverage
        if self.dynamic_max_leverage is not None:
            return max(1.0, min(base, self.dynamic_max_leverage))
        return base

    def effective_ratchet_stage1_pct(self) -> float:
        base = self.cfg.ratchet_stage1_trigger_pct
        if self.dynamic_ratchet_stage1_pct is not None:
            return max(0.3, min(base, self.dynamic_ratchet_stage1_pct))
        return base

    def apply_brain_directive(self, directive: dict[str, Any], now_ms: int) -> None:
        action = str(directive.get("action", "HOLD")).upper()
        if action in ("REDUCE_LEVERAGE", "EMERGENCY_DERISK"):
            target_lev = directive.get("target_max_leverage")
            if target_lev is not None:
                self.dynamic_max_leverage = max(1.0, min(self.cfg.max_leverage, float(target_lev)))
        if action in ("TIGHTEN_RATCHET", "EMERGENCY_DERISK"):
            bps = directive.get("ratchet_trigger_bps")
            if bps is not None:
                self.dynamic_ratchet_stage1_pct = max(0.3, min(self.cfg.ratchet_stage1_trigger_pct, float(bps) / 100.0))
        pause_mins = int(directive.get("pause_new_entries_mins") or 0)
        if pause_mins > 0 or action in ("PAUSE_NEW_ENTRIES", "EMERGENCY_DERISK"):
            mins = max(pause_mins, 15 if action == "EMERGENCY_DERISK" else 0)
            self.pause_new_entries_until_ms = max(self.pause_new_entries_until_ms, now_ms + mins * 60_000)

    def check_account_circuit_breaker(self, account: AccountSnapshot) -> str | None:
        if abs(account.daily_drawdown_pct) >= self.cfg.daily_max_drawdown_pct and account.daily_drawdown_pct < 0:
            self.halted_reason = (
                f"DAILY_DRAWDOWN_BREACH({account.daily_drawdown_pct:.2f}% <= -{self.cfg.daily_max_drawdown_pct:.2f}%)"
            )
            return self.halted_reason
        return self.halted_reason

    def evaluate_intent(
        self,
        intent: Intent,
        account: AccountSnapshot,
        positions: dict[str, PositionSnapshot],
        now_ms: int,
        wallet: str = "",
    ) -> GuardrailVerdict:
        """5-gate non-bypassable audit on every Intent emitted by the Untrusted Sandbox."""
        kind = intent.kind.upper()

        # Non-trading read/query intents pass lightweight rate limit
        if kind in ("ASK_BRAIN", "ALERT"):
            return GuardrailVerdict(True, "APPROVED_META", "Meta intent permitted")

        # Gate 0a: Reject any NaN / Inf numeric fields (prevents IEEE-754 comparison bypass)
        for fld_name, fld_val in (
            ("notional_usd", intent.notional_usd),
            ("max_leverage", intent.max_leverage),
            ("hard_stop_pct", intent.hard_stop_pct),
            ("pct", intent.pct),
            ("account.equity_usd", account.equity_usd),
            ("account.total_notional_usd", account.total_notional_usd),
        ):
            try:
                if not math.isfinite(float(fld_val)):
                    return GuardrailVerdict(False, "E_NON_FINITE_NUMBER", f"Rejected non-finite {fld_name}={fld_val}")
            except (TypeError, ValueError):
                return GuardrailVerdict(False, "E_NON_FINITE_NUMBER", f"Invalid numeric {fld_name}={fld_val}")

        # Gate 0: High-frequency anomaly circuit breaker (> 5 trading intents in 60s)
        cutoff = now_ms - 60_000
        self._recent_intent_ts = [t for t in self._recent_intent_ts if t >= cutoff]
        if len(self._recent_intent_ts) >= 5 and kind not in ("CLOSE_PERP", "TIGHTEN_STOP", "DEFI_ESCAPE"):
            return GuardrailVerdict(False, "E_ANOMALY_RATE_LIMIT", "Blocked >5 trading intents within 60s")

        # Always permit risk-reducing actions (CLOSE_PERP, TIGHTEN_STOP, DEFI_ESCAPE after whitelist)
        if kind == "CLOSE_PERP":
            if intent.coin.upper() not in positions:
                return GuardrailVerdict(False, "E_NO_OPEN_POSITION", f"No active position for {intent.coin}")
            cloid = deterministic_cloid(wallet or self.cfg.wallet_address, intent.coin, "CLOSE", now_ms // 15_000)
            self._recent_intent_ts.append(now_ms)
            return GuardrailVerdict(True, "APPROVED_CLOSE", "Risk-reducing close approved", cloid=cloid)

        if kind == "TIGHTEN_STOP":
            if intent.coin.upper() not in positions:
                return GuardrailVerdict(False, "E_NO_OPEN_POSITION", f"No active position for {intent.coin}")
            cloid = deterministic_cloid(wallet or self.cfg.wallet_address, intent.coin, "TIGHTEN", now_ms // 15_000)
            return GuardrailVerdict(True, "APPROVED_TIGHTEN_STOP", "Monotonic stop tightening approved", cloid=cloid)

        # Gate 1: DeFi contract whitelist & zero MaxUint256 approval
        if kind in ("DEFI_ESCAPE", "DEFI_ROTATE"):
            if intent.unlimited_approval:
                return GuardrailVerdict(False, "E_UNLIMITED_APPROVAL_BLOCKED", "MaxUint256 unlimited approval forbidden")
            allowed_addrs = BLUECHIP_DEFI_CONTRACTS.get(intent.protocol.lower(), set())
            if not allowed_addrs:
                return GuardrailVerdict(False, "E_DEFI_PROTOCOL_NOT_WHITELISTED", f"Unsupported DeFi protocol: {intent.protocol}")
            if intent.contract_address and intent.contract_address.lower() not in allowed_addrs:
                return GuardrailVerdict(
                    False,
                    "E_DEFI_CONTRACT_NOT_WHITELISTED",
                    f"Target contract {intent.contract_address} not in official {intent.protocol} allowlist",
                )
            cloid = deterministic_cloid(wallet or self.cfg.wallet_address, intent.asset or intent.protocol, kind, now_ms // 30_000)
            self._recent_intent_ts.append(now_ms)
            return GuardrailVerdict(True, f"APPROVED_{kind}", "Audited blue-chip DeFi intent approved", cloid=cloid)

        if kind != "OPEN_PERP":
            return GuardrailVerdict(False, "E_UNKNOWN_INTENT_KIND", f"Rejected unknown intent kind: {kind}")

        # --- OPEN_PERP strict 5-gate verification ---
        if self.check_account_circuit_breaker(account):
            return GuardrailVerdict(False, "E_ACCOUNT_HALTED", str(self.halted_reason))

        if now_ms < self.pause_new_entries_until_ms:
            return GuardrailVerdict(False, "E_BRAIN_PAUSE_ACTIVE", "Quant-Brain temporarily paused new entries")

        coin = intent.coin.upper()
        # Gate 2: Top-20 liquid perp allowlist
        if coin not in TOP20_LIQUID_PERPS:
            return GuardrailVerdict(False, "E_COIN_NOT_WHITELISTED", f"{coin} is outside Top-20 liquid perp allowlist")

        if intent.side not in ("LONG", "SHORT"):
            return GuardrailVerdict(False, "E_INVALID_SIDE", f"Invalid side: {intent.side}")

        # Gate 3: Per-coin mutex (prevents hourly snowball doubling) + max holdings
        if coin in positions and abs(positions[coin].size) > 1e-12:
            return GuardrailVerdict(False, "E_SAME_COIN_POSITION_EXISTS", f"Position already open on {coin}; snowball doubling blocked")

        max_holdings = min(self.cfg.max_open_holdings, account.max_open_holdings)
        if len(positions) >= max_holdings:
            return GuardrailVerdict(False, "E_MAX_OPEN_HOLDINGS", f"Active holdings {len(positions)} >= cap {max_holdings}")

        # Gate 4: Order notional & account-level leverage hard cap
        if intent.notional_usd <= 0.0:
            return GuardrailVerdict(False, "E_INVALID_NOTIONAL", "Notional must be > 0")
        if intent.notional_usd > self.cfg.max_single_order_usd:
            return GuardrailVerdict(
                False,
                "E_SINGLE_ORDER_CAP",
                f"Order ${intent.notional_usd:.2f} exceeds single-order cap ${self.cfg.max_single_order_usd:.2f}",
            )

        eff_max_lev = min(self.effective_max_leverage(), account.max_leverage_cap)
        if intent.max_leverage > eff_max_lev:
            return GuardrailVerdict(
                False,
                "E_LEVERAGE_CAP_BREACH",
                f"Requested leverage {intent.max_leverage:.2f}x exceeds cage cap {eff_max_lev:.2f}x",
            )

        equity = max(0.0, account.equity_usd)
        projected_notional = account.total_notional_usd + intent.notional_usd
        if equity <= 0.0 or (projected_notional / equity) > eff_max_lev + 1e-6:
            proj_lev = (projected_notional / equity) if equity > 0 else 999.0
            return GuardrailVerdict(
                False,
                "E_ACCOUNT_LEVERAGE_BREACH",
                f"Projected account leverage {proj_lev:.2f}x exceeds hard cage {eff_max_lev:.2f}x",
            )

        # Gate 5: 128-bit deterministic cloid idempotency lock (1-minute bucket per coin+side)
        cloid = deterministic_cloid(wallet or self.cfg.wallet_address, coin, f"OPEN_{intent.side}", now_ms // 60_000)
        if cloid in self._seen_cloids:
            return GuardrailVerdict(False, "E_DUPLICATE_CLOID", f"Duplicate order suppressed by cloid {cloid}")

        # Gate 6 (Line-6 Hardware Law): Anti-Churn Daily Fee Burn Cap <= 0.25% Equity
        # Exempt ONLY when daily realized net profit >= 3.0x projected daily fees.
        self._roll_utc_day_if_needed(now_ms)
        est_order_fee = intent.notional_usd * (self.cfg.est_taker_fee_bps / 10_000.0)
        cur_daily_fees = max(self.daily_fees_usd, max(0.0, float(account.daily_fees_usd)))
        projected_fees = cur_daily_fees + est_order_fee
        cur_realized_pnl = max(self.daily_realized_pnl_usd, float(account.daily_realized_pnl_usd))
        fee_cap_usd = equity * (self.cfg.daily_max_fee_burn_pct / 100.0)
        profit_exempt = cur_realized_pnl >= (self.cfg.fee_burn_profit_exemption_multiple * projected_fees)
        if equity > 0.0 and projected_fees > fee_cap_usd + 1e-9 and not profit_exempt:
            return GuardrailVerdict(
                False,
                "E_FEE_CHURN_CAP_BREACH",
                (
                    f"Line-6 Anti-Churn Cage blocked OPEN_PERP: projected daily fees ${projected_fees:.2f} "
                    f"> {self.cfg.daily_max_fee_burn_pct:.2f}% equity cap (${fee_cap_usd:.2f}) "
                    f"and realized net profit ${cur_realized_pnl:.2f} < 3x fees"
                ),
            )

        self._seen_cloids.add(cloid)
        if len(self._seen_cloids) > 1024:
            self._seen_cloids.clear()
        self._recent_intent_ts.append(now_ms)
        return GuardrailVerdict(
            approved=True,
            code="APPROVED_OPEN_PERP",
            reason="Passed all 6 Iron Risk Cage gates",
            cloid=cloid,
            adjusted_notional_usd=intent.notional_usd,
            adjusted_leverage=min(intent.max_leverage, eff_max_lev),
        )

    def compute_survival_stop_plan(
        self,
        pos: PositionSnapshot,
        now_ms: int,
        force_breakeven: bool = False,
        wallet: str = "",
    ) -> StopOrderPlan | None:
        """Survival Fastpath (runs in Trusted Shell, bypasses sandbox):

        1. Missing native L1 stop -> place initial hard stop immediately.
        2. Profit >= stage2_trigger -> monotonically raise stop to stage2_lock.
        3. Profit >= stage1_trigger (or force_breakeven & pnl > 0.25%) -> raise stop to stage1_lock.
        Stop price NEVER moves backward (strictly monotonic).
        """
        if pos.entry_px <= 0 or pos.mark_px <= 0 or abs(pos.size) <= 1e-12:
            return None

        is_long = pos.side.upper() == "LONG"
        hard_pct = self.cfg.hard_stop_pct / 100.0
        st1_trig = self.effective_ratchet_stage1_pct()
        st1_lock = self.cfg.ratchet_stage1_lock_pct / 100.0
        st2_trig = self.cfg.ratchet_stage2_trigger_pct
        st2_lock = self.cfg.ratchet_stage2_lock_pct / 100.0

        desired_px = pos.entry_px * (1.0 - hard_pct) if is_long else pos.entry_px * (1.0 + hard_pct)
        reason = "NATIVE_HARD_STOP"
        saved_est = 0.0

        if pos.unrealized_pnl_pct >= st2_trig:
            desired_px = pos.entry_px * (1.0 + st2_lock) if is_long else pos.entry_px * (1.0 - st2_lock)
            reason = "RATCHET_STAGE2_LOCK"
            saved_est = abs(pos.size) * abs(desired_px - (pos.entry_px * (1.0 - hard_pct) if is_long else pos.entry_px * (1.0 + hard_pct)))
        elif pos.unrealized_pnl_pct >= st1_trig or (force_breakeven and pos.unrealized_pnl_pct >= 0.25):
            desired_px = pos.entry_px * (1.0 + st1_lock) if is_long else pos.entry_px * (1.0 - st1_lock)
            reason = "RATCHET_STAGE1_BREAKEVEN"
            saved_est = abs(pos.size) * abs(desired_px - (pos.entry_px * (1.0 - hard_pct) if is_long else pos.entry_px * (1.0 + hard_pct)))

        desired_px = round(desired_px, 6)

        # Enforce strict monotonicity against existing L1 stop order
        if pos.stop_px is not None and pos.stop_px > 0:
            if is_long and desired_px <= pos.stop_px * 1.0002:
                return None
            if not is_long and desired_px >= pos.stop_px * 0.9998:
                return None

        cloid = deterministic_cloid(
            wallet or self.cfg.wallet_address,
            pos.coin,
            f"STOP_{reason}_{round(desired_px, 3)}",
            now_ms // 10_000,
        )
        return StopOrderPlan(
            coin=pos.coin.upper(),
            side=pos.side.upper(),
            close_is_buy=not is_long,
            size=abs(pos.size),
            trigger_px=desired_px,
            reason=reason,
            cloid=cloid,
            saved_usd_est=round(saved_est, 4),
        )
