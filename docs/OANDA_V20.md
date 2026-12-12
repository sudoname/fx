# OANDA v20 integration contract

Source: https://developer.oanda.com/rest-live-v20/introduction/
Development guide: https://developer.oanda.com/rest-live-v20/development-guide/

Practice REST: https://api-fxpractice.oanda.com/v3
Practice streaming: https://stream-fxpractice.oanda.com/v3
Use Bearer authentication from OANDA_API_TOKEN in the private environment. Never log or commit tokens. Discover accounts via GET /accounts; explicitly select OANDA_ACCOUNT_ID before any order. Live hosts are prohibited in this project phase.

## Required endpoints (relative to /v3)
- GET /accounts
- GET /accounts/{accountID}/summary
- GET /accounts/{accountID}/instruments
- GET /instruments/{instrument}/candles (bid/ask, complete candles only, paginated)
- GET /accounts/{accountID}/pricing
- GET /accounts/{accountID}/pricing/stream (stream host)
- POST /accounts/{accountID}/orders (practice only, disabled by default)
- GET /accounts/{accountID}/openTrades
- GET /accounts/{accountID}/openPositions
- GET /accounts/{accountID}/transactions/sinceid
- GET /accounts/{accountID}/transactions/stream (stream host)

## Safety and evidence
Reuse persistent connections; documented ceilings are 120 REST requests/sec, 20 streams, 2 new connections/sec. Use conservative limits, bounded backoff for reads, and reconcile ambiguous writes before any retry. Stream prices are sampled, not full tick history. Preserve bid/ask, source timestamps, receipt timestamps and transaction IDs. No profitability claim until actual after-cost holdout and practice evidence. No live orders. This document specifies intended implementation, not verified connectivity.
