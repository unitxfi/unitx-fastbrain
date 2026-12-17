# UnitX FastBrain (`unitx-fastbrain`)

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Strategy Pack](https://img.shields.io/badge/Strategy%20Pack-v2%20(20%20MIT%20Strategies)-blue.svg)](strategies/catalog.json)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Custody](https://img.shields.io/badge/Custody-100%25%20Non--Custodial-black.svg)](#split-zone-architecture)

**Open-Source MIT Quant Strategy Library (20 Battle-Tested Templates) + 15bps Real-Friction 20-Crash Torture Bench + Split-Zone Non-Custodial Execution Kernel.**

> **中文简介**：UnitX 官方开源量化策略旗舰库（MIT 协议）——内置 **20 套覆盖生息套利、低吸防爆、趋势动量/链上美股、事件与预测市场的实战策略**，全部附带零代码滑块规范（`PARAMS_SCHEMA`）与三行大白话说明书，100% 通过 **L1 静态安全沙箱 + L2 毒瘤极端输入 + L3 `>= 15bps` 真实摩擦与 20 场景暴跌压测**。欢迎量化开发者提交 MIT 策略 PR 赚取真实协议分润！

---

## Why `unitx-fastbrain`?

Most open-source crypto trading bots fail live markets because they ignore slippage/fees, lack flash-crash protection, or expose exchange keys inside untrusted strategy code. `unitx-fastbrain` fixes all three:

1. **Zero Custody & Split-Zone Isolation**: Strategy code (`on_tick(ctx)`) executes inside a restricted pure-compute sandbox (`--network=none`, zero private keys, strict AST allowlist) and can only emit declarative `Intent` objects. The outer **Trusted Shell** enforces the **6-Line Iron Risk Cage** (exchange-native L1 `reduceOnly` hard stop, monotonic two-phase breakeven profit ratchet, leverage cap, blue-chip whitelist, 128-bit `cloid` idempotency, and `0.25%` anti-churn fee ceiling).
2. **Brutal Verification Before Production (`>= 15bps` + 20 Disasters)**: Every single strategy in `strategies/` must achieve **Grade S/A** with **0 duplicate orders** across 20 deterministic Crypto + DeFi + Cross-Market crisis replays (Yen Carry unwind, -12% flash crash, SVB USDC depeg, Aave 99% utilization spike, Polymarket tariff shock) plus NaN/Inf toxic fuzzing.
3. **Zero-GitHub Friendly (`PARAMS_SCHEMA` + 3-Line Behavior Spec)**: Every strategy declares bounded slider metadata (`min`, `max`, `step`, `default`) and bilingual 3-line plain-language rules (`entry`, `stop_loss`, `profit_lock`) so both human traders and AI agents (via [UnitX MCP](https://unitxfi.com)) can inspect, tune, and deploy safely without reading boilerplate.
4. **4-Market Unified `UnitXContext`**: Access Perpetuals, Blue-Chip DeFi (`Aave V3`, `Morpho`, `Pendle`), Prediction Markets (`Polymarket`), On-Chain US Stocks (`NVDAc`/`TSLAc`/`AAPLc`), real-time `Sensum` risk lights, and `Phi-GDI` tail-risk cones from a single deterministic dataclass.

---

## Quickstart (60 Seconds, Zero API Keys Required)

```bash
git clone https://github.com/unitxfi/unitx-fastbrain.git
cd unitx-fastbrain
pip install -e .

# 1. Run 20-scenario Crypto + DeFi Crash Torture Bench on any strategy
unitx bench strategies/02_dip_ratchet_sniper.py --scenarios all

# 2. Verify all 20 MIT strategies (L1 AST + Schema + Anti-Clone Dedup + L2 Fuzz + L3 15bps)
python3 scripts/verify_catalog_pr.py
python3 -m unittest discover -s tests -v

# 3. Run locally in zero-risk dry-run mode
UNITX_DRY_RUN=1 unitx-fastbrain run --strategy strategies/01_overnight_ratchet_shield.py
```

---

## Strategy Pack v2 — 20 Audited MIT Strategies (`strategies/catalog.json`)

### 1. Yield & Arbitrage · 稳健生息与套利 (5)
| ID | Strategy File | Risk | Default Lev | Core Edge |
| :--- | :--- | :---: | :---: | :--- |
| `00` | [`00_unified_wbeth_bnsol_dual_yield.py`](strategies/00_unified_wbeth_bnsol_dual_yield.py) | `LOW` | `1.0x` | Unified account `WBETH`/`BNSOL` staking yield + 1x perp short funding carry |
| `03` | [`03_aave_depeg_evacuator.py`](strategies/03_aave_depeg_evacuator.py) | `LOW` | `1.5x` | Gas-justified idle `USDC` Aave/Morpho rotation + instant depeg escape & 1x hedge |
| `04` | [`04_pendle_hl_delta_neutral.py`](strategies/04_pendle_hl_delta_neutral.py) | `LOW` | `1.5x` | DeFi yield + 1x perp short funding minus `P05` tail drag & gas net-APY harvester |
| `06` | [`06_funding_carry_harvester.py`](strategies/06_funding_carry_harvester.py) | `LOW` | `1.0x` | Multi-asset positive funding ranker net of orderbook spread & squeeze tail risk |
| `07` | [`07_cross_venue_basis_arb.py`](strategies/07_cross_venue_basis_arb.py) | `MEDIUM` | `1.5x` | Mean-reversion fade on basis dislocations wide enough to beat `15bps` friction |

### 2. Crash Shields & Dip Snipers · 低吸与防爆护盾 (5)
| ID | Strategy File | Risk | Default Lev | Core Edge |
| :--- | :--- | :---: | :---: | :--- |
| `01` | [`01_overnight_ratchet_shield.py`](strategies/01_overnight_ratchet_shield.py) | `LOW` | `2.0x` | Pure zero-entry overnight crash shield + monotonic breakeven profit ratchet |
| `02` | [`02_dip_ratchet_sniper.py`](strategies/02_dip_ratchet_sniper.py) | `MEDIUM` | `2.0x` | 15m sharp-dip washout sniper under Sensum green light & P05 tail gate |
| `08` | [`08_tiered_dip_grid_accumulator.py`](strategies/08_tiered_dip_grid_accumulator.py) | `MEDIUM` | `1.5x` | Hard-capped 3-tier adaptive pullback grid (no martingale) gated by Sensum |
| `09` | [`09_vol_squeeze_breakout_shield.py`](strategies/09_vol_squeeze_breakout_shield.py) | `MEDIUM` | `2.0x` | Realized volatility squeeze breakout paired with tight `1.4%` fakeout stop |
| `10` | [`10_drawdown_tiered_protector.py`](strategies/10_drawdown_tiered_protector.py) | `LOW` | `1.5x` | Pure portfolio 3-tier drawdown guardian (`-1.5%` lock → `-2.75%` trim → `-4.0%` flat) |

### 3. Trend, Momentum & On-Chain Equities · 趋势动量与链上美股 (5)
| ID | Strategy File | Risk | Default Lev | Core Edge |
| :--- | :--- | :---: | :---: | :--- |
| `11` | [`11_multi_tf_ema_momentum.py`](strategies/11_multi_tf_ema_momentum.py) | `MEDIUM` | `2.0x` | Fast/slow EMA spread aligned with 5m & 15m directional slope |
| `12` | [`12_breakout_trailing_ratchet.py`](strategies/12_breakout_trailing_ratchet.py) | `MEDIUM` | `2.0x` | Donchian channel breakout clearing `15bps` buffer + monotonic trailing lock |
| `13` | [`13_relative_strength_pairs.py`](strategies/13_relative_strength_pairs.py) | `MEDIUM` | `1.5x` | Cross-sectional LONG leader / SHORT laggard rotation suppressing market beta |
| `14` | [`14_oi_momentum_surge_rider.py`](strategies/14_oi_momentum_surge_rider.py) | `MEDIUM` | `1.5x` | Open-interest expansion + price impulse rider filtering crowded funding traps |
| `15` | [`15_base_us_equity_open_momentum.py`](strategies/15_base_us_equity_open_momentum.py) | `MEDIUM` | `1.5x` | On-chain US stocks (`NVDAc`/`TSLAc`/`AAPLc`) NY open-window momentum + SEC light |

### 4. Events, Macro & Prediction Markets · 事件与预测市场 (5)
| ID | Strategy File | Risk | Default Lev | Core Edge |
| :--- | :--- | :---: | :---: | :--- |
| `05` | [`05_poly_news_hedge_bot.py`](strategies/05_poly_news_hedge_bot.py) | `MEDIUM` | `1.5x` | High-liquidity Polymarket 5m odds jump + Sensum check → linked perp hedge |
| `16` | [`16_polymarket_ev_kelly_sniper.py`](strategies/16_polymarket_ev_kelly_sniper.py) | `MEDIUM` | `1.5x` | Cross-market EV dislocation sniper sized with strict `0.25x` fractional Kelly |
| `17` | [`17_macro_event_vol_defender.py`](strategies/17_macro_event_vol_defender.py) | `LOW` | `1.25x` | Pre/post FOMC & CPI entropy shield trimming excess leverage before binary whipsaws |
| `18` | [`18_whale_flow_filter_follower.py`](strategies/18_whale_flow_filter_follower.py) | `MEDIUM` | `1.5x` | `$1M+` smart-money flow follower with Sensum entropy & funding anti-trap filter |
| `19` | [`19_combo_correlation_guard.py`](strategies/19_combo_correlation_guard.py) | `LOW` | `1.5x` | Audits hidden same-direction beta stacking across perp & event-linked clusters |

---

## PR-to-Earn: Submit a Strategy & Earn Protocol Fee Share

Quant developers and AI builders can contribute new MIT strategies directly to `strategies/` (see [CONTRIBUTING.md](CONTRIBUTING.md)):

1. Add `strategies/<slug>.py` defining `PARAMS_SCHEMA`, `BEHAVIOR_SUMMARY`, and synchronous `on_tick(ctx: UnitXContext) -> list[Intent]`.
2. Register your strategy in `strategies/catalog.json` with your `author_builder_code`.
3. Verify locally (`python3 scripts/verify_catalog_pr.py && python3 -m unittest discover -s tests -v`) — automated CI enforces L1 AST security, alpha-renamed AST anti-clone dedup, L2 toxic fuzzing, L3 `>=15bps` anti-churn, and Grade S/A on the 20-crash torture bench.
4. Once merged, every live deployment using your strategy credits real USDC protocol Builder fee share to your `author_builder_code`.

---

## Split-Zone Architecture & Docker

```bash
docker build -t unitx-fastbrain:latest .
docker build -f Dockerfile.sandbox -t unitx-fastbrain-sandbox:latest .
```

- Website & Live AI Cockpit: https://unitxfi.com
- MCP Server & Agent Skills: [unitx-mcp](https://github.com/unitxfi/unitx-mcp) · [unitx-skills](https://github.com/unitxfi/unitx-skills) · [unitx-plugin](https://github.com/unitxfi/unitx-plugin)
- License: [MIT](LICENSE)
