# Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Fixed
- Fixed the CLI `analyze` flow so base-asset inputs (for example `BTC`) continue
  to use the base symbol for Sonar and technical aggregation while still fetching
  OHLCV data from the correctly qualified market pair.

## [0.1.0] — 2026-07-27

Initial implementation of the Notion plan
*"Crypto Trading Automation Plan — Perplexity Computer API"*.

### Added
- **Safety core** — paper-first `TRADE_MODE`, live double gate, read-only
  external kill switch, no-withdrawal guarantee.
- **Data layer** — CoinMarketCap client with disk cache and graceful
  degradation; CCXT gateways for Crypto.com, Binance, Bybit, OKX, Kraken;
  daily universe builder.
- **Kraken CLI transport** — optional market-data gateway and execution broker
  wrapping `krakenfx/kraken-cli`, with subcommand allowlist, permanent
  funding-movement block, and paper/live command mapping.
- **Signals** — pure-Python RSI, MACD, Bollinger, EMA cross, ATR, volume
  z-score; weighted 0–10 technical score; Perplexity Sonar qualitative overlay
  with strict JSON extraction, disk cache, and neutral fallback. The qualitative
  layer is **veto-only and hard-capped at 15% influence**: it can lower a score
  or force SKIP, never raise one; a neutral fallback is ignored rather than
  treated as bearish. ACT/WATCH/SKIP thresholds at 7 and 4.
- **Risk** — pre-trade gate (kill switch, daily loss cap, max drawdown,
  concurrent positions, trades/day, allowlist, cooldown, staleness, notional
  bounds) and ATR-based position sizing with 2R take-profit.
- **Execution** — broker protocol with paper, CCXT live, and Kraken CLI
  backends behind a fallback-safe router.
- **Portfolio** — SQLite (WAL) store with positions, orders, signals, equity,
  and API costs; win rate, profit factor, expectancy, R-multiple, Sharpe.
- **Cost tracking** — versioned pricing table, per-event cost meter, daily and
  monthly budgets with soft/hard thresholds, cache-hit accounting, run-rate
  projection, cost per signal and per closed trade, `desk costs` CLI.
- **Reporting** — daily and weekly markdown reports; outbound-only Slack
  (webhook or bot token) and Telegram notifiers with Block Kit payloads.
- **Backtesting** — historical replay reusing production indicator and sizing
  code, benchmarked against buy & hold.
- **Ops** — APScheduler cron runner, Typer CLI, Dockerfile, docker-compose,
  Makefile, GitHub Actions CI with ruff, black, **blocking mypy**, and pytest
  across Python 3.11 and 3.12, plus a `pre-push` hook (`make hooks`) that runs
  the same gates locally and refuses to push tracked secret/state files.
- **Docs** — README setup guide, architecture, runbook, costs, Kraken CLI, and
  Slack setup.
