# AGENTS.md — AI Strategy Authoring Guide for `unitx-sdk`

When writing or modifying a trading/risk strategy for `unitx-fastbrain`, follow this exact contract so the strategy passes AST hygiene, runs deterministically inside the airgapped `--network=none` sandbox, and achieves Grade `S` on `unitx bench`.

## 0. `UnitXContext` & `Intent` Quick-Reference Contract (Read First)

Import strictly from `unitx_sdk`:
```python
from unitx_sdk import Intent, UnitXContext, calc_breakeven_days, calc_defi_perp_net_apy
```

- **Time & Persistent State**: `ctx.ts_ms: int`, `ctx.ts: int`, `ctx.state: dict[str, Any]` (runtime slider overrides arrive in `ctx.state.get("params", {})`).
- **Market / Risk Lookups (methods, NOT bare dicts)**:
  - `ctx.perp(coin) -> PerpSnapshot | None` (`.mark_px`, `.change_5m_pct`, `.change_15m_pct`, `.change_24h_pct`, `.funding_ann_pct`, `.open_interest_usd`, `.spread_bps`)
  - `ctx.sensum(coin) -> SensumSignal` (`.risk_light` `"GREEN"|"YELLOW"|"RED"`, `.is_red`, `.is_yellow`, `.conflict_entropy`, `.headline`)
  - `ctx.tail_risk(coin) -> TailRiskSnapshot` (`.p05_pct`, `.p50_pct`, `.p95_pct`, `.cvar95_pct`, `.skew`, `.regime`)
  - `ctx.defi(asset, protocol="aave-v3", chain="base") -> DefiPoolSnapshot | None` (`.supply_apy_pct`, `.borrow_apy_pct`, `.utilization_pct`, `.health_factor`, `.peg_deviation_bps`, `.data_fresh`)
  - `ctx.poly(slug) -> PolySnapshot | None` / `ctx.poly_markets: dict[str, PolySnapshot]` (`.slug`, `.yes_prob_pct`, `.prob_change_5m_pct`, `.liquidity_usd`, `.linked_symbol`)
  - `ctx.position(coin) -> PositionSnapshot | None` / `ctx.has_position(coin) -> bool` / `ctx.positions: dict[str, PositionSnapshot]` (`.side`, `.size`, `.entry_px`, `.mark_px`, `.notional_usd`, `.unrealized_pnl_pct`, `.leverage`, `.stop_px`)
  - `ctx.account: AccountSnapshot` (`.equity_usd`, `.daily_drawdown_pct`, `.total_notional_usd`, `.max_leverage_cap`, `.max_open_holdings`, `.daily_fees_usd`)
  - `ctx.brain: BrainSnapshot` (`.action`, `.target_max_leverage`, `.ratchet_trigger_bps`, `.pause_new_entries_mins`, `.answers`)
  - `ctx.signal(key) -> dict | None` / `ctx.custom_signals: dict[str, dict]`
- **Intent Factory (`ctx.intent`)**:
  - `ctx.intent.open_perp(coin, side, notional_usd, max_leverage=2.0, hard_stop_pct=1.8, reason="")`
  - `ctx.intent.close_perp(coin, pct=1.0, reason="")`
  - `ctx.intent.tighten_stop(coin, mode="BREAKEVEN", reason="")`
  - `ctx.intent.defi_escape(protocol, asset, chain="base", pct=1.0, hedge_perp_coin="", hedge_notional_usd=0.0, reason="")`
  - `ctx.intent.defi_rotate(from_protocol, to_protocol, asset, chain="base", notional_usd=0.0, reason="")`
  - `ctx.intent.ask_brain(question, coin="", reason="")`
- **Deterministic Math Helpers**:
  - `calc_defi_perp_net_apy(defi_apy_pct, hl_funding_ann_pct, p05_tail_drag_pct=0.0, rebalance_gas_usd=0.25, notional_usd=10_000.0, hold_days=30.0)`
  - `calc_breakeven_days(current_apy_pct, target_apy_pct, migration_cost_usd, notional_usd)`
- **Catalog Strategy Metadata**: Every PR strategy under `strategies/` MUST also define top-level literal `PARAMS_SCHEMA` and bilingual `BEHAVIOR_SUMMARY` (`zh` & `en` with `entry`, `stop_loss`, `profit_lock`), and guard floats with `math.isfinite(...)` (avoid `frozenset`; use `tuple`/`set`).

## 1. Mandatory Entrypoint Signature

Every strategy file MUST export a pure, deterministic, **strictly synchronous** function `def on_tick(ctx: UnitXContext) -> list[Intent]`:

```python
from unitx_sdk import Intent, UnitXContext

def on_tick(ctx: UnitXContext) -> list[Intent]:
    eth = ctx.perp("ETH")
    intel = ctx.sensum("ETH")
    risk = ctx.tail_risk("ETH")
    if eth is None:
        return []
    if intel.is_red or risk.p05_pct <= -8.0:
        return [ctx.intent.tighten_stop("ETH", mode="BREAKEVEN", reason="red_or_tail")]
    if not ctx.has_position("ETH") and eth.change_15m_pct <= -0.70 and not intel.is_red:
        return [
            ctx.intent.open_perp(
                coin="ETH",
                side="LONG",
                notional_usd=100.0,
                max_leverage=2.0,
                hard_stop_pct=1.8,
                reason="15m_dip_sniper",
            )
        ]
    return []
```

## 2. Hard Rules Inside the Sandbox

1. **Zero Network / Zero Secrets / Zero Filesystem Writes**: Never import `os`, `sys`, `subprocess`, `socket`, `urllib`, `requests`, `httpx`, `ctypes`, `shutil`, or call `eval`/`exec`/`open`.
2. **Use Only Allowed Pure Stdlib + `unitx_sdk`**: `math`, `statistics`, `decimal`, `collections`, `dataclasses`, `typing`, `json`, `unitx_sdk`.
3. **Pure & Deterministic**: Never call `time.time()` or `random.random()`; always read `ctx.ts_ms` and `ctx.state` so `unitx bench` and `provenance_receipts` replay bit-for-bit.
4. **Never Assume Unchecked Execution**: Every `Intent` is audited by the outer Trusted Shell Iron Risk Cage (Top-20 perp allowlist, blue-chip DeFi contract allowlist, zero `MaxUint256`, hard leverage cap, 1s native `reduceOnly` L1 stop floor).
5. **On-Demand Brain Queries**: Because the sandbox has `--network=none`, read `ctx.brain` for the latest Quant-Brain decision capsule, or emit `ctx.intent.ask_brain(question=...)` to receive the answer on the next tick.

## 3. Self-Healing Verification Loop

After generating or editing `strategy.py`, ALWAYS run:
```bash
unitx check strategy.py
unitx bench strategy.py --scenarios all --json-out bench_report.json
```
Inspect any failed scenarios in `bench_report.json`, refine thresholds, and re-run until `grade in ("S", "A")` and `duplicate_orders == 0`.

## 4. IRON LAW — Public Open-Source OPSEC & Zero Self-Disclosure (Mandatory)

Every contributor and AI agent maintaining `unitx-fastbrain` (or any public `unitxfi/*` repository) MUST obey these 6 unbreakable rules before committing or syncing to any public repository:

1. **NEVER Hardcode Real Secrets/IPs Inside Blacklists ("Anti-Leak Blacklist Leak")**: Never write real production IPs, private hostnames, internal region/AZ codes, or corporate entity names into public linter/gate blacklists. Public OPSEC gates MUST use generic structural regexes (e.g., blocking all non-RFC5737 IPv4 addresses, generic cloud region patterns, and generic key prefixes).
2. **RFC 5737 Test IPs Only**: Any IP address used in tests, examples, or docs MUST come strictly from RFC 5737 documentation blocks (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) or loopback (`127.0.0.1`).
3. **Zero Infrastructure & Deployment Topology Disclosure**: Public strategy files, `catalog.json`, `README.md`, and `CONTRIBUTING.md` MUST NEVER expose real datacenter cities, cloud providers, physical AZ IDs, container runtime internals, fleet slot counts, or host filesystem paths.
4. **Zero Corporate Entity & Operational Metric Self-Disclosure**: Never expose legal entity names, multi-jurisdiction holding structures, cold-start user counts, or internal codenames in public repositories or public strategy metadata.
5. **Zero Bytecode / Build Artifact Leaks**: Never commit or rsync `__pycache__/`, `*.pyc`, `.env*`, `*.pem`, or local cache directories to any public repo. Always verify `git ls-files | grep -E '\.pyc$|__pycache__'` returns empty before push.
6. **Mandatory Pre-Push Full-Tree OPSEC Audit**: Before EVERY push to a public repository, run a full-tree scan verifying zero non-RFC5737 IPv4s, zero cloud region strings, zero private keys, and zero `.pyc` files across the entire staged/tracked tree.

