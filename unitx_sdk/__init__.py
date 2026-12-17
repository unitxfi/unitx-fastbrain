"""UnitX AI-Native Strategy SDK (zero-dependency pure dataclasses & deterministic math)."""
from .math_utils import calc_breakeven_days, calc_defi_perp_net_apy
from .types import (
    AccountSnapshot,
    BrainSnapshot,
    DefiPoolSnapshot,
    Intent,
    IntentBuilder,
    PerpSnapshot,
    PolySnapshot,
    PositionSnapshot,
    SensumSignal,
    TailRiskSnapshot,
    UnitXContext,
)

__all__ = [
    "AccountSnapshot",
    "BrainSnapshot",
    "DefiPoolSnapshot",
    "Intent",
    "IntentBuilder",
    "PerpSnapshot",
    "PolySnapshot",
    "PositionSnapshot",
    "SensumSignal",
    "TailRiskSnapshot",
    "UnitXContext",
    "calc_breakeven_days",
    "calc_defi_perp_net_apy",
]
