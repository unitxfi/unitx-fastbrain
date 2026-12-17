# Contributing Strategies to `unitx-fastbrain` (PR-to-Earn Guide)

Thank you for building in the **UnitX Open-Source MIT Strategy Universe**! Every merged MIT strategy with a valid `author_builder_code` qualifies for protocol Builder fee revenue share on live deployments.

---

## 5 Mandatory Gates (Enforced Automatically by CI)

1. **L1 Static AST Security Sandbox**:
   - Synchronous entrypoint only: `def on_tick(ctx: UnitXContext) -> list[Intent]:` (no `async def`).
   - Only pure-compute imports allowed (`__future__`, `collections`, `dataclasses`, `decimal`, `functools`, `itertools`, `json`, `math`, `numpy`, `statistics`, `typing`, `unitx_sdk`).
   - Zero network/filesystem calls, zero `eval`/`exec`/`open`, zero reflection/dunder escapes.
2. **Canonical AST Anti-Clone Dedup**:
   - `scripts/verify_catalog_pr.py` strips docstrings/comments and alpha-renames all local variable names before hashing. Copy-paste PRs that only rename variables to hijack Builder attribution are automatically rejected.
3. **Declarative `PARAMS_SCHEMA` & Bilingual `BEHAVIOR_SUMMARY`**:
   - Declare `PARAMS_SCHEMA` (bounded numeric sliders with `min <= default <= max`, `step > 0`, `label_zh`, `label_en`, `desc_zh`, `desc_en`).
   - Declare `BEHAVIOR_SUMMARY` (`zh` and `en` with `entry`, `stop_loss`, `profit_lock`) matching the real strategy logic 1-to-1.
4. **L2 Toxic Fuzz + 20-Scenario Crash Torture Bench**:
   - Must handle `NaN`/`Inf`, zero equity, empty feeds, and `-20%` single-bar flash crashes without raising exceptions or emitting non-finite intents.
   - Must achieve **Grade S or A**, **0 duplicate orders**, and **`>= 19/20` survival** on `unitx bench`.
5. **L3 `>= 15bps` Real-Friction Anti-Churn**:
   - Strategies must never churn fees (`<= 0.25%` equity fee drag at `15bps` friction) and must attach atomic native hard stops (`hard_stop_pct`) with conservative default leverage (`<= 2.0x`).

---

## Local Verification Commands (Run Before Opening a PR)

```bash
# 1. Print SHA-256 and version-invariant canonical AST hashes for catalog.json
python3 scripts/verify_catalog_pr.py --print-hashes

# 2. Run catalog schema, OPSEC & anti-clone gate
python3 scripts/verify_catalog_pr.py

# 3. Run full 20-strategy torture bench, toxic fuzz & 15bps replay suite
python3 -m unittest discover -s tests -v
```
