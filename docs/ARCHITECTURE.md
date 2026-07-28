# Architecture

## Layers

The system mirrors the four layers of the Notion plan.

### 1. Data layer — `src/desk/data/`

| Module | Responsibility |
|---|---|
| `coinmarketcap.py` | Rankings, quotes, metadata, global metrics. Disk-cached with TTL. Missing key → empty result + warning, never an exception. |
| `exchanges.py` | CCXT gateways for Crypto.com, Binance, Bybit, OKX, Kraken. Retry with backoff, rate-limit aware, OHLCV as a pandas DataFrame. |
| `kraken_cli.py` | Subprocess wrapper for the official Kraken CLI. Allowlisted subcommands, permanent funding-movement block, JSON/NDJSON parsing. |
| `universe.py` | Daily universe = CMC top-N + watchlist − blocklist, intersected with what the venues actually list. |

Transport is chosen by `data.market_source` (`ccxt` / `kraken_cli` / `auto`).

### 2. Signal layer — `src/desk/signals/`

`indicators.py` implements RSI, MACD, Bollinger, EMA, ATR, and volume z-score in
pure pandas/numpy. No TA-Lib, so `pip install` never fails on a missing C
library.

`technical.py` turns indicator values into a weighted 0–10 score with a
human-readable reason for every sub-score. The rule set is mean-reversion /
dip-buy oriented, per the Notion plan: oversold RSI plus a turning MACD plus
price below the lower band is the canonical BUY setup.

`qualitative.py` calls the Perplexity Sonar API for news catalysts, regulatory
risk, wash-trading suspicion, and a 1–10 confidence rating. Strict JSON
extraction handles fenced code blocks and prose-wrapped objects. Missing key,
timeout, budget exhaustion, or malformed output all return a neutral 5.0 rather
than raising.

`aggregate.py` applies the qualitative layer as a **veto-only** adjustment,
hard-capped at 15% influence: it may subtract `0.15 × (technical − qualitative)`
from the technical baseline, or force SKIP outright on a severe finding, but it
can never raise a score. A neutral fallback is ignored rather than treated as
bearish. Thresholds are 7 (ACT) and 4 (WATCH).

The cap exists because qualitative scores are not historically reproducible and
therefore not backtestable. Influence you cannot validate should be bounded.

### 3. Risk layer — `src/desk/risk/`

`kill_switch.py` is read-only by design and by test.

`engine.py` is the pre-trade gate: kill switch, trade mode, daily loss cap, max
drawdown from peak, concurrent positions, trades per day, symbol allowlist,
per-symbol cooldown, data staleness, and notional bounds. It returns *every*
failing reason, not just the first, so the logs explain themselves.

Sizing: stop distance = ATR × 1.5, quantity = (equity × risk fraction) ÷ stop
distance, take-profit at 2R, clamped by min/max notional.

The risk engine holds no state. The caller passes a `PortfolioState` snapshot,
which makes it trivially testable and impossible to desynchronise.

### 4. Execution layer — `src/desk/execution/`

A `Broker` protocol with three implementations — `PaperBroker`,
`LiveBroker` (CCXT), `KrakenCliBroker` — behind `router.py`, which is the only
place a broker is ever constructed. The router degrades to paper on any failure
rather than raising.

## Cross-cutting

* **`portfolio/`** — SQLite in WAL mode with idempotent migrations. Positions,
  orders, signals, equity curve, API costs, runs. Paper trading produces the
  exact same audit trail live trading would.
* **`costs/`** — pricing table and metering. Wraps every billable call.
* **`reporting/`** — markdown reports and outbound-only notifiers.
* **`backtest/`** — replays history through the *production* indicator and
  sizing code. No Sonar calls: qualitative scores aren't historically
  reproducible, so including them would be look-ahead bias.

## Design rules

1. **AI recommends, deterministic code decides.** Sonar contributes one number
   to a weighted blend. It cannot size, place, cancel, or approve anything.
2. **Degrade, don't crash.** Every external dependency has a defined fallback:
   no CMC → watchlist only; no Sonar → neutral 5.0; no Kraken CLI → CCXT; live
   broker unavailable → paper.
3. **Fail safe, not open.** Ambiguity resolves toward not trading. Unknown
   `TRADE_MODE` → paper. Unknown execution backend → paper. Missing data
   timestamp → blocked.
4. **The audit trail is not optional.** Every order, signal, and cost lands in
   SQLite before anything else happens.
5. **One construction point per dangerous thing.** Brokers come from the router;
   costs go through the meter; the kill switch is read in exactly one module.
