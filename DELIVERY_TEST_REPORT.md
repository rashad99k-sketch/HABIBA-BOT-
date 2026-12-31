# HABIBA-BOT safety edition: delivery and test report

## Delivery status

The safety changes are on branch `feat/institutional-trade-protection`. The implementation commit is `4a9f73a01ad5fefae909727483df046de49fb632` (`Add institutional trade protection and recovery guards`). Packaging documentation and safe environment defaults are included in the delivered source tree after that commit.

The project has no configured Git remote. No CI run or pull request is available from this checkout. No changes were merged to `main`.

This is a **paper-mode engineering build**, not a live-trading approval. No real trading orders were submitted. BingX Demo/VST was not exercised.

## Changes included

- `.env.example`: shipped configuration now defaults to `PAPER_MODE=true` and `ENABLE_LIVE_TRADING=false`.
- `ggpbot.py`: adds entry, post-fill, and ongoing protection checks; retains uncertain/partial exposure in recovery hold; prioritizes confirmed emergency protection ahead of ordinary management; emits debounced protection status.
- `ggp_position_sizing.py`: adds a rounded-execution check for stop loss including stop buffer, estimated fees, and slippage, capped at 9% of required trade margin. Allocation sizing itself is not changed.
- `trade_protection.py`: pure calculations for stop risk, liquidation snapshot assessment, and live PnL loss-cap comparison.
- `ggp_recovery.py`: restores TP1 state when independent exchange fill evidence proves TP1 occurred across a crash window, even if the saved remainder was already updated.
- `test_trade_protection.py`, `test_recovery_lifecycle.py`, `test_margin_risk_policy_10pct.py`, and `test_position_sizing_policy.py`: deterministic mock and regression coverage for the revised protections and recovery edge cases.
- `test_env_startup_loading.py`: regression coverage for the shipped paper-mode/live-disabled defaults.
- `BINGX_SAFETY_SOURCE_NOTES.md`: records reviewed exchange documentation and the pre-entry preview limitation.
- `README.md`: installation, paper-mode run instructions, protection behavior, and deployment limitations.
- The delivery archive omits `.git`, local `.env` credentials, generated SQLite journals, runtime logs, Python caches, and the older nested release ZIP.

## Protection and recovery behavior

### Loss ceiling

The hard ceiling is `MAX_TRADE_LOSS_PCT = 9.0`, measured against the trade's required or exchange-reported margin rather than portfolio equity or notional. The rounded execution validator includes the structural stop distance, configured stop buffer, two-sided fee estimate, and conservative slippage estimate. Post-fill checks use reported fill and margin data when available. The open-position manager evaluates exchange-reported unrealized PnL against margin.

The prior allocation-based position-sizing policy and its separate `MAX_TRADE_RISK_PCT` input remain in place. The new ceiling rejects execution; it does not move the structural stop or silently change the allocation sizing policy.

### Liquidation guard

The guard accepts liquidation risk only from a fresh BingX position snapshot with valid side and price geometry. It compares the reported liquidation boundary with the structural stop using direction-aware logic and configurable fee/slippage buffers. Confirmed danger raises an emergency protection state and routes through the existing reduce-only close and exchange-verification path.

Missing or stale data becomes `PROTECTION_UNVERIFIED`, blocks new entries, and is not interpreted as safe. A missing liquidation field alone does not trigger a close. No hypothetical liquidation price is derived from leverage.

### Recovery and stop handling

Exchange position evidence is authoritative when reconciling local state. Partial or uncertain entry outcomes retain a recovery hold and active-trade lock when exposure may exist. The TP1 fix requires independent verified fill evidence; open orders are not treated as fills. Existing recovery state and stop verification remain in use. A stop query result of `UNKNOWN` is not treated as `MISSING`, so it must not lead to an automatic duplicate stop order. Exposure is not reported closed until exchange confirmation.

The implementation reuses the existing exchange synchronization and trade-management components rather than introducing a second competing manager. Protection checks take priority over ordinary management when a safety condition is confirmed.

## Verification results

| Check | Result |
|---|---:|
| Targeted protection, recovery, sizing-policy, and BingX execution tests in paper mode | 150 passed |
| Environment startup and runtime safety tests before adding the final template assertion | 12 passed |
| Full suite after all code and template changes: `PAPER_MODE=true ENABLE_LIVE_TRADING=false python -m pytest -q` | 550 passed, 1 warning |
| `python -m compileall -q .` | Passed |
| `PAPER_MODE=true ENABLE_LIVE_TRADING=false BINGX_API_KEY='' BINGX_API_SECRET='' python preflight.py` | Passed |
| `git diff --check` before implementation commit | Passed |
| Exchange orders during development/testing | None |

The full suite warning is a Pandas deprecation warning in `test_professional_discovery_scanner.py`, which uses `Timestamp.utcnow()`. A targeted test run also printed an async mock event-handler `AttributeError` for a `SimpleNamespace` lacking `symbol`; this resembles the pre-existing event logging issue and remains unresolved. Neither message caused a test failure.

The full suite initially had two protection-test failures because test fixtures inherited stale global native-stop state. The fixtures were corrected to set the intended native stop explicitly, then the full suite passed. Existing tests were not deleted. Sizing regression expectations were updated to enforce the newly requested margin-based ceiling while keeping allocation sizing intact.

## Acceptance limits and residual risks

- **Pre-entry liquidation preview:** not implemented. The reviewed BingX position endpoint describes existing positions; the reviewed order-test schema does not establish hypothetical position-liquidation risk. No pre-entry liquidation guarantee is claimed.
- **Exchange integration:** no BingX Demo/VST or live-account order, stop, partial-close, or failure-path test was run. Paper-mode unit tests do not establish exchange execution behavior.
- **Cross margin and account context:** liquidation can depend on wallet equity, other positions, risk tiers, and fees. This code does not replace BingX's authoritative account-level risk engine.
- **24/7 reliability:** uptime, process supervision, real network failure recovery, and operational monitoring were not validated in this task.
- **CI/PR:** unavailable because this local repository snapshot has no configured Git remote.
- **Native stop uncertainty:** unknown status blocks unsafe assumptions and duplicate creation; an unresolved status still needs recovery/operator resolution through verified exchange evidence.

The build is suitable for local paper-mode evaluation. It is not certified or represented as ready for real-money deployment.
