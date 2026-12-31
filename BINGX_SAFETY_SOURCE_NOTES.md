# BingX safety source notes

Research checked on 2026-12-31 while reviewing the uploaded HABIBA-BOT snapshot.

## Exchange position data and liquidation price

The BingX Swap Account API reference describes `GET /openApi/swap/v2/user/positions` as returning **current open positions** with PnL, liquidation price, leverage, and margin information. The inspected reference does not describe a hypothetical pre-entry liquidation-price calculation endpoint.

Source: [BingX Swap Account API Reference — Query Position Data](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md)

## Why not calculate liquidation from leverage alone

BingX's forced-liquidation guidance explains that isolated and cross-margin risk use different formulas. Cross-margin risk aggregates maintenance margin and closing fees across cross positions against account balance/equity after isolated margin and frozen assets. Maintenance margin depends on position notional risk tiers, and fees depend on the account's taker-fee/VIP rate. The article's explicit isolated example formula is not a valid general cross-margin preview.

Source: [BingX Perpetual Futures — Forced Liquidation Rules](https://bingx.com/en/support/articles/16934295548441-perpetualfuturesforcedliquidationrules)

## Order-test endpoint scope

The official `/openApi/swap/v2/trade/order/test` documentation describes supported order parameters and the returned order fields, but the inspected response schema does not provide a hypothetical position liquidation-price/risk result. Its order-test behavior must not be treated as liquidation preview evidence without a separate documented response contract.

Source: [BingX API Docs — Swap Order Test](https://developers.bingx.com/api-docs/en?view=docs&id=swap-v2-trade-order-test-post)

## Engineering consequence

For this implementation, liquidation danger is evaluated only from a fresh, valid BingX position snapshot after exposure exists. No approximate isolated formula is presented as authoritative for Cross or Hedge accounts. A true pre-entry liquidation guarantee remains unimplemented unless BingX provides an authoritative hypothetical-risk endpoint with enough account, risk-tier, fee, margin-mode, and position-mode inputs.
