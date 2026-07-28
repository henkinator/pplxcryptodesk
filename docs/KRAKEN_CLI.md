# Kraken CLI transport

[krakenfx/kraken-cli](https://github.com/krakenfx/kraken-cli) is Kraken's
official command-line client: MIT-licensed, a single zero-dependency Rust
binary, 151 commands, NDJSON/JSON output, and a built-in paper-trading sandbox.
This project supports it as an optional transport for market data and execution.

## Install

```bash
curl --proto '=https' --tlsv1.2 -LsSf \
  https://github.com/krakenfx/kraken-cli/releases/latest/download/kraken-cli-installer.sh | sh
```

macOS (Apple Silicon and Intel) and Linux (x86_64, ARM64) are supported; on
Windows use WSL. Prebuilt binaries are also on GitHub Releases, or build from
source with `cargo install --git https://github.com/krakenfx/kraken-cli`.

Verify:

```bash
kraken status && kraken ticker BTCUSD
```

## Credentials

**Public market data requires no API key.** That's the main reason this
transport exists: you get a working data feed before configuring anything.

For private operations, credentials live in the Kraken CLI's own credential
store or its environment variables. This project **never passes secrets as CLI
arguments**, because `argv` is readable by any process on the host. If you find
yourself writing `--api-key` anywhere, stop.

Point the app at a non-`PATH` binary with `KRAKEN_CLI_BIN=/opt/bin/kraken`.

## Configuration

```yaml
# config/config.yaml
data:
  market_source: "auto"      # ccxt | kraken_cli | auto
execution:
  backend: "kraken_cli"      # paper | ccxt | kraken_cli
```

`auto` uses the Kraken CLI when the binary is present and healthy, otherwise
falls back to CCXT.

Check what actually resolved:

```bash
desk doctor
```

## Command mapping

| Operation | CCXT | Kraken CLI |
|---|---|---|
| Ticker | `fetch_ticker("BTC/USD")` | `kraken ticker BTCUSD -o json` |
| Candles | `fetch_ohlcv("BTC/USD", "1h")` | `kraken ohlc BTCUSD --interval 60 -o json` |
| Order book | `fetch_order_book("BTC/USD")` | `kraken orderbook BTCUSD --count 10 -o json` |
| Paper buy | *(simulated locally)* | `kraken paper buy BTCUSD --volume 1 --type market` |
| Live buy | `create_order(...)` | `kraken order buy BTCUSD --volume 1 --type market` |
| Cancel | `cancel_order(id)` | `kraken cancel <id>` |
| Streaming | ccxt.pro | `kraken ws ticker BTC/USD` |

Symbol conversion between the two styles (`BTC/USD` ↔ `BTCUSD`) is handled by
`to_cli_symbol()` / `to_ccxt_symbol()`, with longest-quote-first matching so
`BTCUSDT` resolves to `BTC/USDT` rather than `BTC/USD` plus a stray `T`.

Every invocation appends `-o json` and the wrapper parses both plain JSON and
NDJSON.

## Safety constraints enforced by this wrapper

1. **Subcommand allowlist.** Only `status`, `version`, `ticker`, `ohlc`,
   `orderbook`, `trades`, `balance`, `positions`, `paper`, `order`, and `cancel`
   may run. Anything else raises `KrakenCliBlockedCommandError`.
2. **Funding movement is permanently blocked** — `withdraw`, `transfer`,
   `deposit`, `send`, `fund`, `subaccount`, `earn`, `stake`, `unstake`. This
   check runs *before* the allowlist, so it always wins, in every trade mode.
3. **Live orders are double-gated.** `kraken order` is only ever constructed
   when `TRADE_MODE=live` **and**
   `LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK`. In paper mode the wrapper can
   only emit `kraken paper`.
4. **The risk gate and kill switch apply identically** to this backend. Nothing
   about choosing the Kraken CLI relaxes any limit.
5. **No secrets in argv.** Ever.
6. **Timeouts and non-zero exits** raise `KrakenCliError`; market-data helpers
   catch it and degrade (returning `None` or an empty DataFrame) rather than
   crashing the pipeline.

## MCP caveat

The Kraken CLI ships an MCP server (`kraken mcp -s all`) that exposes all
commands as tools for AI agents. **This project does not enable it, and you
should not point an autonomous agent at order-placement scope.**

The architectural rule throughout this codebase is: AI recommends and explains,
deterministic code decides and executes. An LLM with `kraken order` in its tool
list violates that rule — there's no risk gate, no position sizing, no kill
switch between the model and the exchange. If you want agent access, expose
read-only market-data commands only.

## When to prefer which transport

**Use CCXT when** you need multiple venues (Crypto.com, Binance, Bybit, OKX),
spread-based order routing, or a venue Kraken doesn't list.

**Use the Kraken CLI when** you want a zero-credential start, you're
Kraken-only, you prefer a first-party paper sandbox over a locally simulated
one, or you want one fewer Python dependency in the execution path.

Running `market_source: auto` with `execution.backend: paper` is a reasonable
default: real Kraken data with no keys, fills simulated locally where you
control the slippage and fee model.
