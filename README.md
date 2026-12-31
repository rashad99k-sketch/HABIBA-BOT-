# HABIBA-BOT safety edition

This package contains the HABIBA-BOT source with trade-risk, liquidation-snapshot, and recovery protections. It is a **paper-mode engineering build**, not a release certified for live trading. No real BingX orders were used in development or testing.

## Requirements

- Python 3.10 or newer.
- Network access for installing the pinned Python dependencies and, at runtime, market/exchange connectivity.
- BingX credentials are not included. The sample environment file contains empty credential fields.

## Install and run in paper mode

From the project directory on Linux or macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
PAPER_MODE=true ENABLE_LIVE_TRADING=false python preflight.py
PAPER_MODE=true ENABLE_LIVE_TRADING=false python -m pytest -q
PAPER_MODE=true ENABLE_LIVE_TRADING=false python ggpbot.py
```

On Windows, install Python 3.10 or newer, copy `.env.example` to `.env`, keep `PAPER_MODE=true` and `ENABLE_LIVE_TRADING=false`, then run `RUN_WINDOWS.bat`. `RUN_TESTS.bat` installs dependencies, runs preflight, and runs pytest.

The copied `.env` is ignored by Git and must remain private. Do not put credentials in the project ZIP, source control, logs, screenshots, or support messages. The SQLite trade journal is local runtime state and is excluded from the delivery archive.

## Safety behavior

The execution validator estimates structural-stop loss from rounded quantity, contract size, leverage, actual required margin, configured stop buffer, estimated two-sided fees, and slippage. It rejects an entry above `MAX_TRADE_LOSS_PCT = 9.0` of the trade's margin. Existing allocation sizing and the separate legacy `MAX_TRADE_RISK_PCT` policy remain distinct.

After exposure exists, protection reads a fresh BingX position snapshot. It uses exchange-reported liquidation price, mark price, entry, stop geometry, and snapshot age to assess liquidation proximity. Missing or stale data is unknown: new entries are blocked and recovery is retained. Missing liquidation price alone does not trigger a close. Confirmed danger routes through the existing reduce-only close and exchange-verification path.

Partial or uncertain entry results are held for reconciliation so they are not treated as a verified flat state. Recovery uses exchange evidence and local journal state. Open orders alone are not treated as proof of a fill. Native stop status `UNKNOWN` is not treated as proof that a stop is missing and must not prompt a duplicate stop order.

## Known limits before any deployment

BingX's reviewed position endpoint reports liquidation data for existing positions. The reviewed documentation does not establish an authoritative hypothetical liquidation preview before entry. This build therefore does not promise a pre-entry liquidation guarantee. Cross-margin liquidation can depend on account equity, other positions, risk tiers, and fees.

This work was not tested against BingX Demo/VST or a live account. Long-running 24/7 operation, exchange-side failure recovery, and real order/close behavior have not been validated. Do not enable live trading based only on local tests or this archive. Perform a separate, authorized Demo/VST integration review first.

See [DELIVERY_TEST_REPORT.md](DELIVERY_TEST_REPORT.md) for exact test results, commit details, and remaining risks. The reviewed exchange-source notes are in [BINGX_SAFETY_SOURCE_NOTES.md](BINGX_SAFETY_SOURCE_NOTES.md).
