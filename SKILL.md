---
name: unitx-fastbrain
description: Write, benchmark (20 crypto+DeFi crash scenarios), and run non-custodial 24x7 Split-Zone strategies on Hyperliquid, Polymarket, and blue-chip DeFi (Aave V3, Morpho, Pendle) with cryptographic provenance.
---

# UnitX FastBrain Skill

Use this skill whenever the user asks to create, audit, stress-test, or deploy an autonomous 24×7 trading or DeFi protection strategy on UnitX.

## Quick-Reference `UnitXContext` Contract (Zero-Guessing API)

Every strategy exports a **strictly synchronous** `def on_tick(ctx: UnitXContext) -> list[Intent]` importing from `unitx_sdk`:

- **Lookups (callable methods)**:
  - `ctx.perp(coin)` -> `.mark_px`, `.change_5m_pct`, `.change_15m_pct`, `.change_24h_pct`, `.funding_ann_pct`, `.open_interest_usd`, `.spread_bps`
  - `ctx.sensum(coin)` -> `.risk_light` (`GREEN`/`YELLOW`/`RED`), `.is_red`, `.is_yellow`, `.conflict_entropy`
  - `ctx.tail_risk(coin)` -> `.p05_pct`, `.p50_pct`, `.p95_pct`, `.cvar95_pct`, `.skew`, `.regime`
  - `ctx.defi(asset, protocol="aave-v3", chain="base")` -> `.supply_apy_pct`, `.borrow_apy_pct`, `.health_factor`, `.peg_deviation_bps`, `.data_fresh`
  - `ctx.poly(slug)` / `ctx.poly_markets` -> `.yes_prob_pct`, `.prob_change_5m_pct`, `.liquidity_usd`, `.linked_symbol`
  - `ctx.position(coin)` / `ctx.has_position(coin)` / `ctx.positions` -> `.side`, `.size`, `.entry_px`, `.mark_px`, `.notional_usd`, `.unrealized_pnl_pct`, `.leverage`
  - `ctx.account` -> `.equity_usd`, `.daily_drawdown_pct`, `.total_notional_usd`, `.max_leverage_cap`
  - `ctx.brain` -> `.action`, `.target_max_leverage`, `.answers`; `ctx.signal(key)` / `ctx.custom_signals`; `ctx.state` (UI slider overrides in `ctx.state.get("params", {})`); `ctx.ts_ms`
- **Intents (`ctx.intent`)**: `open_perp(...)`, `close_perp(coin, pct=1.0, reason="")`, `tighten_stop(coin, mode="BREAKEVEN", reason="")`, `defi_escape(...)`, `defi_rotate(...)`, `ask_brain(...)`.
- **Math helpers**: `calc_defi_perp_net_apy(...)`, `calc_breakeven_days(...)`.

## Workflow

1. Read `AGENTS.md` for full sandbox constraints, `PARAMS_SCHEMA`/`BEHAVIOR_SUMMARY` format, and OPSEC rules.
2. Start from one of the **20 audited MIT blueprints** in `strategies/` (indexed in `strategies/catalog.json` across `YIELD_ARBITRAGE`, `SHIELD_DIP_SNIPER`, `TREND_MOMENTUM`, and `EVENT_PREDICTION`).
3. Run `unitx check <file.py>`, `unitx bench <file.py> --scenarios all`, and `python3 scripts/verify_catalog_pr.py` before submitting a PR or deploying live.
4. Never request or log withdraw-capable private keys; only use zero-withdrawal Hyperliquid Agent API keys (`HL_AGENT_KEY_FILE`) or local TEE signing.
