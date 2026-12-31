# HABIBA-BOT post-entry 9% protection: delivery and test report

## Delivery status

The implementation and test changes are committed on independent branch `feat/institutional-trade-protection` as `f38c7b28cb67038c675714036ee8164184ffb838`, based on `7587de2635b3ade327c9f21a5268367c01f89232`. A follow-up delivery-report commit records the final package status; final branch HEAD is provided in the handoff. No remote is configured, so no push, CI run, or pull request is available; nothing was merged to `main`.

This is a **paper-mode engineering build**, not a live-trading approval. Development and tests used deterministic mocks/paper mode with live trading disabled. No real BingX orders were submitted. BingX Demo/VST was not exercised. Do not interpret the ZIP or passing tests as live readiness.

## Changes and lifecycle

- `ggpbot.py`: the entry path retains estimated structural-stop risk as telemetry only; it no longer rejects a trade solely because the estimate exceeds 9%. After a fill, the monitor accepts only a fresh, identity-matched BingX `OPEN` position with explicit verification. The manager requires actual exchange entry price, side, mode, quantity, margin, leverage, mark, unrealized PnL, and contract size before calculating the emergency loss percentage. Missing, stale, mismatched, or incomplete data remains `PROTECTION_UNVERIFIED`/`RECOVERY_HOLD` and blocks new entries. Position parsing also handles signed One-Way `positionAmt` and does not invent leverage if the exchange omits it.
- `trade_protection.py`: adds a deterministic estimate that treats exchange unrealized PnL as gross price PnL and subtracts one estimated closing fee and one estimated exit-slippage amount. The monitor calculates `max(0, -net_unrealized_pnl) / actual_position_margin * 100`; a result at or above `MAX_TRADE_LOSS_PCT = 9.0` blocks new entries and routes through the existing protective close path. No ROE-only shortcut is used.
- `ggp_position_sizing.py`: the rounded execution validator still checks existing margin, stop geometry, contract-size and leverage constraints. Its stop-risk estimate is telemetry only and does not impose the 9% entry gate or resize the order.
- Existing liquidation protection remains independent: missing liquidation price alone does not cause a close; confirmed danger still uses the existing close/reconciliation flow. Pending close state prevents competing close decisions; partial/unknown close outcomes remain subject to exchange reconciliation and are not reported closed without confirmation.
- The implementation reuses the current manager, `ExchangeSyncService`, reduce-only execution, and recovery behavior. It adds no competing execution engine and does not introduce a separate exchange-poll loop.
- The estimator records realized PnL, funding, and already-paid trading fees separately when upstream state has them, but does not assume or deduct those values in its net-unrealized calculation. Entry-time per-position values for those items are not established here. Only the prospective closing fee and exit slippage are estimated; BingX's unrealized-PnL contract must be confirmed in Demo/VST before deployment.

**Lifecycle:** `ENTRY_REQUESTED` → exchange-confirmed fill → symbol/side/mode/quantity-matched BingX position → fresh required monitor data → `LOSS_CAP_MONITORING_ACTIVE`. At the threshold, entries are blocked and the existing verified reduce-only close/reconciliation path is prioritized. Missing evidence never counts as safe or as a confirmed close.

**Unchanged scope:** no strategy selection, indicators, signal/entry rules, structural-stop calculation, original allocation sizing, leverage policy, TP1/TP2, trailing, break-even, Profit Brain, Telegram/dashboard/routes, or public API behavior was intentionally changed. The structural stop is neither moved nor resized to meet 9%.

## Verification results

All checks below were run against the current working tree with paper mode enabled and live trading disabled; no real orders were sent.

| Check | Result |
|---|---:|
| Targeted protection, sizing-policy, BingX execution, and recovery mock tests | 194 passed |
| Full suite: `PAPER_MODE=true ENABLE_LIVE_TRADING=false python3 -m pytest -q` | 582 passed, 1 warning |
| `python3 -m compileall -q .` | Passed |
| `PAPER_MODE=true ENABLE_LIVE_TRADING=false BINGX_API_KEY='' BINGX_API_SECRET='' python3 preflight.py` | Passed (`PREFLIGHT OK`) |
| `git diff --check` | Passed |
| Real trading orders during development/testing | None |

The full-suite warning is the Pandas deprecation warning in `test_professional_discovery_scanner.py` for `Timestamp.utcnow()`. The targeted recovery run also printed an async mock event-handler `AttributeError` for a `SimpleNamespace` without `symbol`; it did not fail a test and remains unresolved.

The added deterministic cases cover BUY/SELL losses at 2%, 5%, 8.99%, 9%, 9.5%, and 12%; verified-position gating; actual margin differing from local sizing margin; loss monitoring despite missing liquidation price; incomplete/stale data recovery hold; and signed One-Way position parsing. Existing mock regression suites cover partial and uncertain entries/closes, timeouts, duplicate-action prevention, and restart recovery.

## Package and residual risks

The updated safety ZIP is `/home/ubuntu/work/HABIBA-BOT-SAFETY-EDITION.zip`, rebuilt from committed source after the delivery-report commit. It contains 114 tracked project files, including the report and required application/test files. Archive integrity and required-file presence were verified; `.git`, local `.env` credentials, SQLite journals/databases, runtime logs, Python caches, and nested release ZIPs were excluded. The final ZIP SHA-256 is supplied in the handoff alongside final branch HEAD.

- **Exchange integration:** no BingX Demo/VST or live-account order/close test was run. Mocks cannot prove exchange field semantics, reduce-only behavior, partial fills, or API failure recovery.
- **PnL semantics:** this implementation treats the exchange unrealized field as gross price PnL, then estimates one closing fee and one exit-slippage cost. Realized PnL, funding, and already-paid trading fees are not included in that estimate. Verify exact BingX fields and fee accounting in Demo/VST.
- **Margin and market metadata:** the monitor requires exchange-reported position margin and leverage and contract size from the position or exchange market metadata. Missing values fail closed to recovery hold; no portfolio-wide margin substitution is made.
- **Liquidation and cross margin:** the guard uses the exchange-reported liquidation price from a fresh position snapshot. Cross-margin liquidation may depend on account-wide equity, other positions, risk tiers, and fees; the local guard does not replace BingX's risk engine.
- **CI/PR:** unavailable because this checkout has no configured remote.
- **24/7 operations:** uptime, supervision, real network recovery, and operational alerting were not validated.

This build is for local paper-mode evaluation and review only. It is **not certified, tested, or represented as ready for live trading**.
