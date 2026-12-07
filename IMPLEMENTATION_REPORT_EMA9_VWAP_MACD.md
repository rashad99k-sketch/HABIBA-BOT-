# HABIBA-BOT — EMA9 + Session VWAP Retest + MACD Management

## Scope

This change integrates the EMA9 / UTC Session VWAP retest strategy with MACD 12/26/9 confirmation and open-position risk management. The existing institutional Watchlist remains the setup authority. The strategy is a gate, not a second scanner or execution engine.

## Entry gate

- Use completed candles only.
- Require a recent EMA9 / Session VWAP cross in the candidate direction.
- Require a subsequent VWAP retest/rejection and directional confirmation.
- Require the latest recent MACD crossover to match the entry side and occur in the favourable zero-line region: BUY bullish crossover below zero; SELL bearish crossover above zero.
- Require current MACD line/signal alignment and expanding directional histogram. Missing, stale, opposing, or weakening confirmation does not create an order.
- Preserve the existing institutional event identity, authorization/journal path, and MACD Anti-Chase veto.

## Open-position MACD management

The existing LiveTradeManager evaluates completed-candle MACD evidence and passes it to the single TradeManagementBoard.

| State | Meaning | Board behaviour |
|---|---|---|
| SUPPORTING_STRONG / SUPPORTING | MACD dominance aligns with the open side | Normal management |
| CAUTION / MACD_TOUCH | Lines converge or touch; momentum weakens | Warning only; no close |
| OPPOSING_PRESSURE | Opposing pressure without a confirmed cross | Warning only |
| PROFIT_PROTECTION | Confirmed opposing cross and positive exchange-reported unrealized PnL | FULL_CLOSE |
| RISK_EXIT | Confirmed opposing cross and zero, negative, or unavailable exchange-reported PnL | FULL_CLOSE |
| NO_DATA | Missing, invalid, insufficient, or stale data | No new MACD exit decision |

BUY and SELL crossover logic is symmetric. Convergence alone is never treated as a confirmed crossover.

## Execution and recovery boundaries

- TradeManagementBoard remains the sole routine decision authority.
- MACD does not submit orders directly.
- A confirmed exit remains pending until exchange FLAT is verified.
- Ambiguous close outcomes remain behind the existing execution-unresolved and reconciliation guards.
- Resolved pre-submit failures can retry through the same verified close path.
- All close orders continue through the existing strict reduce-only execution and exchange-position verification/reconciliation path.
- Existing Native SL/TP, position sizing, leverage, exchange synchronization, Profit Brain, dashboard, scanner, Telegram, threading, API, and recovery architecture remain in place.

## Validation

- Validated code revision before the documentation-only commit: `76c616e1b1e6229b01a053b40c8480bc5b974265`.
- GitHub Actions Sniper V2 integration CI: passed.
- GitHub Actions NAISO Position Sizing and Execution Regression: passed with its hard 120-second test limit unchanged.
- Full pytest suite: **555 passed, 1 warning** (82.74–83.84 seconds across the two workflow runs).
- Python compile and PAPER-mode runtime preflight: passed.
- The warning is the existing Pandas `Timestamp.utcnow` deprecation in `test_professional_discovery_scanner.py`. Test logs also contain non-failing event-handler diagnostics from minimal fixtures without a `symbol` attribute.

## Release status

- Changes are staged in PR #114; `main` is unchanged until the PR is merged.
- No live exchange orders were submitted and no LIVE trading was enabled.
- No production deployment is included.
