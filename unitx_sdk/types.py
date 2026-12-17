"""Strongly-typed deterministic snapshots and Intent payloads for Split-Zone execution."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class PerpSnapshot:
    symbol: str
    mark_px: float
    change_5m_pct: float = 0.0
    change_15m_pct: float = 0.0
    change_24h_pct: float = 0.0
    funding_ann_pct: float = 0.0
    open_interest_usd: float = 0.0
    spread_bps: float = 2.0


@dataclass(frozen=True)
class DefiPoolSnapshot:
    protocol: str          # "aave-v3" | "morpho" | "pendle"
    chain: str             # "base" | "arbitrum" | "ethereum"
    asset: str             # "USDC" | "WETH" | "wstETH" | "cbBTC"
    contract_address: str = ""
    supply_apy_pct: float = 0.0
    borrow_apy_pct: float = 0.0
    utilization_pct: float = 0.0
    tvl_usd: float = 0.0
    health_factor: float = 9.99
    peg_deviation_bps: float = 0.0
    age_secs: int = 0
    data_fresh: bool = True


@dataclass(frozen=True)
class PolySnapshot:
    slug: str
    question: str = ""
    yes_prob_pct: float = 50.0
    prob_change_5m_pct: float = 0.0
    liquidity_usd: float = 0.0
    linked_symbol: str = "BTC"


@dataclass(frozen=True)
class SensumSignal:
    symbol: str
    risk_light: str = "GREEN"     # "GREEN" | "YELLOW" | "RED"
    conflict_entropy: float = 0.2
    headline: str = ""
    evidence_handle: str = ""

    @property
    def is_red(self) -> bool:
        return self.risk_light.upper() == "RED"

    @property
    def is_yellow(self) -> bool:
        return self.risk_light.upper() == "YELLOW"


@dataclass(frozen=True)
class TailRiskSnapshot:
    symbol: str
    p05_pct: float = -5.0
    p50_pct: float = 0.0
    p95_pct: float = 5.0
    cvar95_pct: float = -7.0
    skew: float = 0.0
    regime: str = "REGIME_0"


@dataclass(frozen=True)
class BrainSnapshot:
    action: str = "HOLD"          # HOLD | TIGHTEN_RATCHET | REDUCE_LEVERAGE | PAUSE_NEW_ENTRIES | EMERGENCY_DERISK
    tier: str = "EDGE_ZERO_TOKEN"
    target_max_leverage: float = 2.0
    ratchet_trigger_bps: int = 80
    pause_new_entries_mins: int = 0
    confidence: float = 0.5
    headline: str = ""
    answers: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PositionSnapshot:
    coin: str
    side: str                     # "LONG" | "SHORT"
    size: float
    entry_px: float
    mark_px: float
    notional_usd: float
    unrealized_pnl_pct: float
    leverage: float = 1.0
    stop_px: float | None = None


@dataclass(frozen=True)
class AccountSnapshot:
    equity_usd: float
    daily_drawdown_pct: float = 0.0
    total_notional_usd: float = 0.0
    max_leverage_cap: float = 2.0
    max_open_holdings: int = 3
    daily_fees_usd: float = 0.0
    daily_realized_pnl_usd: float = 0.0


@dataclass(frozen=True)
class Intent:
    kind: str  # OPEN_PERP | CLOSE_PERP | TIGHTEN_STOP | DEFI_ESCAPE | DEFI_ROTATE | ASK_BRAIN | ALERT
    coin: str = ""
    side: str = ""
    notional_usd: float = 0.0
    max_leverage: float = 2.0
    hard_stop_pct: float = 1.8
    mode: str = ""
    protocol: str = ""
    chain: str = ""
    asset: str = ""
    contract_address: str = ""
    pct: float = 1.0
    unlimited_approval: bool = False
    question: str = ""
    reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Intent":
        return cls(
            kind=str(raw.get("kind", "")).upper(),
            coin=str(raw.get("coin", "")).upper(),
            side=str(raw.get("side", "")).upper(),
            notional_usd=float(raw.get("notional_usd", 0.0) or 0.0),
            max_leverage=float(raw.get("max_leverage", 2.0) or 2.0),
            hard_stop_pct=float(raw.get("hard_stop_pct", 1.8) or 1.8),
            mode=str(raw.get("mode", "")),
            protocol=str(raw.get("protocol", "")).lower(),
            chain=str(raw.get("chain", "")).lower(),
            asset=str(raw.get("asset", "")).upper(),
            contract_address=str(raw.get("contract_address", "")),
            pct=float(raw.get("pct", 1.0) or 1.0),
            unlimited_approval=bool(raw.get("unlimited_approval", False)),
            question=str(raw.get("question", "")),
            reason=str(raw.get("reason", "")),
            metadata=dict(raw.get("metadata") or {}),
        )


class IntentBuilder:
    """Ergonomic factory exposed as `ctx.intent` inside strategy code."""

    def open_perp(
        self,
        coin: str,
        side: str,
        notional_usd: float,
        max_leverage: float = 2.0,
        hard_stop_pct: float = 1.8,
        reason: str = "",
    ) -> Intent:
        return Intent(
            kind="OPEN_PERP",
            coin=coin.upper(),
            side=side.upper(),
            notional_usd=float(notional_usd),
            max_leverage=float(max_leverage),
            hard_stop_pct=float(hard_stop_pct),
            reason=reason,
        )

    def close_perp(self, coin: str, pct: float = 1.0, reason: str = "") -> Intent:
        return Intent(kind="CLOSE_PERP", coin=coin.upper(), pct=float(pct), reason=reason)

    def tighten_stop(self, coin: str, mode: str = "BREAKEVEN", reason: str = "") -> Intent:
        return Intent(kind="TIGHTEN_STOP", coin=coin.upper(), mode=mode.upper(), reason=reason)

    def defi_escape(
        self,
        protocol: str,
        asset: str,
        chain: str = "base",
        contract_address: str = "",
        pct: float = 1.0,
        hedge_perp_coin: str = "",
        hedge_notional_usd: float = 0.0,
        reason: str = "",
    ) -> Intent:
        return Intent(
            kind="DEFI_ESCAPE",
            protocol=protocol.lower(),
            chain=chain.lower(),
            asset=asset.upper(),
            contract_address=contract_address,
            pct=float(pct),
            coin=hedge_perp_coin.upper(),
            notional_usd=float(hedge_notional_usd),
            reason=reason,
        )

    def defi_rotate(
        self,
        from_protocol: str,
        to_protocol: str,
        asset: str,
        chain: str = "base",
        contract_address: str = "",
        notional_usd: float = 0.0,
        reason: str = "",
    ) -> Intent:
        return Intent(
            kind="DEFI_ROTATE",
            protocol=to_protocol.lower(),
            chain=chain.lower(),
            asset=asset.upper(),
            contract_address=contract_address,
            notional_usd=float(notional_usd),
            reason=reason,
            metadata={"from_protocol": from_protocol.lower()},
        )

    def ask_brain(self, question: str, coin: str = "", reason: str = "") -> Intent:
        return Intent(kind="ASK_BRAIN", coin=coin.upper(), question=question[:240], reason=reason)


@dataclass
class UnitXContext:
    ts_ms: int
    account: AccountSnapshot
    perps: dict[str, PerpSnapshot] = field(default_factory=dict)
    defi_pools: dict[str, DefiPoolSnapshot] = field(default_factory=dict)
    poly_markets: dict[str, PolySnapshot] = field(default_factory=dict)
    sensum_map: dict[str, SensumSignal] = field(default_factory=dict)
    tail_map: dict[str, TailRiskSnapshot] = field(default_factory=dict)
    positions: dict[str, PositionSnapshot] = field(default_factory=dict)
    brain: BrainSnapshot = field(default_factory=BrainSnapshot)
    custom_signals: dict[str, dict[str, Any]] = field(default_factory=dict)
    soul: str = ""
    lessons: list[dict[str, Any]] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)
    intent: IntentBuilder = field(default_factory=IntentBuilder, repr=False)

    @property
    def ts(self) -> int:
        return self.ts_ms // 1000

    def signal(self, key: str) -> dict[str, Any] | None:
        return self.custom_signals.get(key) or self.custom_signals.get(key.upper())

    def perp(self, symbol: str) -> PerpSnapshot | None:
        return self.perps.get(symbol.upper())

    def defi(self, asset: str, protocol: str = "aave-v3", chain: str = "base") -> DefiPoolSnapshot | None:
        key = f"{protocol.lower()}:{chain.lower()}:{asset.upper()}"
        if key in self.defi_pools:
            return self.defi_pools[key]
        for pool in self.defi_pools.values():
            if pool.protocol.lower() == protocol.lower() and pool.asset.upper() == asset.upper():
                return pool
        return None

    def poly(self, slug: str) -> PolySnapshot | None:
        if slug in self.poly_markets:
            return self.poly_markets[slug]
        low = slug.lower()
        for k, v in self.poly_markets.items():
            if low in k.lower():
                return v
        return None

    def sensum(self, symbol: str) -> SensumSignal:
        return self.sensum_map.get(symbol.upper(), SensumSignal(symbol=symbol.upper()))

    def tail_risk(self, symbol: str) -> TailRiskSnapshot:
        return self.tail_map.get(symbol.upper(), TailRiskSnapshot(symbol=symbol.upper()))

    def position(self, coin: str) -> PositionSnapshot | None:
        return self.positions.get(coin.upper())

    def has_position(self, coin: str) -> bool:
        p = self.position(coin)
        return p is not None and abs(p.size) > 1e-12

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "ts_ms": self.ts_ms,
            "account": asdict(self.account),
            "perps": {k: asdict(v) for k, v in self.perps.items()},
            "defi_pools": {k: asdict(v) for k, v in self.defi_pools.items()},
            "poly_markets": {k: asdict(v) for k, v in self.poly_markets.items()},
            "sensum_map": {k: asdict(v) for k, v in self.sensum_map.items()},
            "tail_map": {k: asdict(v) for k, v in self.tail_map.items()},
            "positions": {k: asdict(v) for k, v in self.positions.items()},
            "brain": asdict(self.brain),
            "custom_signals": self.custom_signals,
            "soul": self.soul,
            "lessons": self.lessons,
            "state": self.state,
        }

    @classmethod
    def from_wire_dict(cls, raw: dict[str, Any]) -> "UnitXContext":
        return cls(
            ts_ms=int(raw.get("ts_ms", 0)),
            account=AccountSnapshot(**(raw.get("account") or {"equity_usd": 0.0})),
            perps={k.upper(): PerpSnapshot(**v) for k, v in (raw.get("perps") or {}).items()},
            defi_pools={k: DefiPoolSnapshot(**v) for k, v in (raw.get("defi_pools") or {}).items()},
            poly_markets={k: PolySnapshot(**v) for k, v in (raw.get("poly_markets") or {}).items()},
            sensum_map={k.upper(): SensumSignal(**v) for k, v in (raw.get("sensum_map") or {}).items()},
            tail_map={k.upper(): TailRiskSnapshot(**v) for k, v in (raw.get("tail_map") or {}).items()},
            positions={k.upper(): PositionSnapshot(**v) for k, v in (raw.get("positions") or {}).items()},
            brain=BrainSnapshot(**(raw.get("brain") or {})),
            custom_signals=dict(raw.get("custom_signals") or {}),
            soul=str(raw.get("soul") or ""),
            lessons=list(raw.get("lessons") or []),
            state=dict(raw.get("state") or {}),
        )
