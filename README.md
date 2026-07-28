# pplx-crypto-desk

A **paper-trading-first** crypto trading automation stack. It builds a daily
universe from CoinMarketCap, pulls market data over CCXT (or the official
Kraken CLI), computes technical indicators locally, overlays a qualitative
research score from the Perplexity Sonar API, blends the two into a single
conviction score, and puts every resulting order through a deterministic risk
gate before anything is executed.

This is a reference implementation of the Notion plan
*"Crypto Trading Automation Plan — Perplexity Computer API"*.

> ### Safety banner — read this before anything else
>
> * **Paper trading is the default.** `TRADE_MODE=paper` simulates every fill.
>   Live trading needs `TRADE_MODE=live` **and** the literal confirmation string
>   `LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK`. Missing either one, the app
>   logs a warning and silently falls back to paper. There is no bypass.
> * **This code never calls a withdrawal endpoint.** Funding-movement commands
>   are hard-blocked at the transport layer. Set your exchange API keys to
>   trade-only with withdrawals disabled anyway — defence in depth.
> * **The kill switch is external and operator-owned.** `touch control/KILL_SWITCH`
>   blocks all new entries while still allowing exits. The application only ever
>   *reads* that file; it can never create or delete it, so a bug or a leaked bot
>   token cannot disable your halt switch.
> * **AI recommends, deterministic code decides.** Sonar contributes a score.
>   It cannot place, size, cancel, or approve an order.
> * Crypto trading carries real risk of total loss. See the
>   [Disclaimer](#disclaimer).

---

## Architecture

```
┌───────────────────────────────────────────────────────────────────────┐
│                   PERPLEXITY (Intelligence Layer)                     │
│                                                                       │
│   ┌──────────────────┐            ┌────────────────────────────┐      │
│   │  Sonar API       │            │  Cost meter + budgets      │      │
│   │  qualitative     │───────────▶│  every call priced,        │      │
│   │  research score  │            │  logged, and capped        │      │
│   └────────┬─────────┘            └────────────────────────────┘      │
└────────────┼──────────────────────────────────────────────────────────┘
             │  0-10 qualitative score (neutral 5.0 if unavailable)
             ▼
┌───────────────────────────────────────────────────────────────────────┐
│                    ORCHESTRATION / DECISION ENGINE                    │
│                                                                       │
│   universe ──▶ indicators ──▶ technical score ──┐                     │
│                                                 ├──▶ final score      │
│                    qualitative score ───┘  veto-only, max 15% drag  │
│                                                                       │
│              ≥ 7 ACT      4–7 WATCH      < 4 SKIP                     │
└───────────┬───────────────────────────────────────────┬───────────────┘
            │                                           │
   ┌────────▼─────────┐                        ┌────────▼──────────────┐
   │   DATA LAYER     │                        │  RISK GATE (24 checks)│
   │                  │                        │  kill switch, DD cap, │
   │ CoinMarketCap    │                        │  daily loss, cooldown,│
   │ CCXT (100+ venue)│                        │  staleness, sizing    │
   │ Kraken CLI       │                        └────────┬──────────────┘
   └──────────────────┘                                 │ allowed + qty
                                              ┌─────────▼─────────────┐
                                              │   EXECUTION LAYER     │
                                              │  paper | ccxt |       │
                                              │  kraken_cli           │
                                              └─────────┬─────────────┘
                                                        │
                                          ┌─────────────▼────────────┐
                                          │  SQLite (WAL) audit trail│
                                          │  + Slack / Telegram      │
                                          │    (outbound only)       │
                                          └──────────────────────────┘
```

---

## Requirements

| Requirement | Notes |
| --- | --- |
| Python 3.11+ | Uses `StrEnum` and PEP 604 unions |
| pip / venv | Standard library |
| Docker + Compose | Optional — only for scheduled deployment |
| Kraken CLI | Optional — see [Kraken CLI](#kraken-cli-optional) |

No API key is required to install, test, or run the CLI. Everything degrades
gracefully with clear warnings.

---

## Setup

### 1. Get the code

```bash
git clone <your-repo-url> pplx-crypto-desk
cd pplx-crypto-desk
```

### 2. Create a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
```

### 3. Install

```bash
pip install -e ".[dev]"
```

Or just `make install`, which does steps 2 and 3 for you.

### 4. Get your API keys

Every key is optional. Start with none, add them as you go.

#### 4a. Perplexity Sonar (qualitative overlay)

1. Go to <https://www.perplexity.ai/account/api/group>
2. Add a payment method and generate an API key.
3. Set `PERPLEXITY_API_KEY`. Choose the model with `PERPLEXITY_MODEL`
   (`sonar`, `sonar-pro`, `sonar-reasoning-pro`, `sonar-deep-research`).

Without this key, the qualitative score is a fixed neutral 5.0 and the system
runs technical-only. Nothing breaks.

#### 4b. CoinMarketCap (universe construction)

1. Sign up free at <https://pro.coinmarketcap.com/signup>
2. Copy the key from the Developer Portal dashboard.
3. Set `COINMARKETCAP_API_KEY`.

The free Basic tier gives 10,000 credits/month, which is plenty for a 30–100
symbol universe. Without it, the universe falls back to your configured
watchlist.

#### 4c. Crypto.com Exchange

1. <https://crypto.com/exchange> → **Settings → API Keys → Create**
2. Permissions: **enable Trading and Read. Leave Withdrawals DISABLED.**
3. Add your server's IP to the allowlist.
4. Set `CRYPTOCOM_API_KEY` and `CRYPTOCOM_API_SECRET`.

#### 4d. Binance

1. <https://www.binance.com/en/my/settings/api-management>
2. Permissions: **Enable Spot & Margin Trading** only.
   **Do not enable withdrawals.** Restrict access to your server IP.
3. Set `BINANCE_API_KEY` and `BINANCE_API_SECRET`.

#### 4e. Optional venues

| Venue | Where | Env vars |
| --- | --- | --- |
| Bybit | <https://www.bybit.com/app/user/api-management> | `BYBIT_API_KEY`, `BYBIT_API_SECRET` |
| OKX | <https://www.okx.com/account/my-api> | `OKX_API_KEY`, `OKX_API_SECRET`, `OKX_API_PASSWORD` |
| Kraken | <https://www.kraken.com/u/security/api> | `KRAKEN_API_KEY`, `KRAKEN_API_SECRET` |

Same rule everywhere: trade-only permissions, withdrawals off, IP allowlisted.

#### 4f. Telegram alerts (optional)

1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token.
2. Send your new bot any message.
3. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` and read
   `result[0].message.chat.id`.
4. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

#### 4g. Slack alerts (optional)

See [docs/SLACK_SETUP.md](docs/SLACK_SETUP.md) for the full walkthrough. Short
version — pick one:

* **Incoming webhook:** create an app at <https://api.slack.com/apps> → *Incoming
  Webhooks* → *Add New Webhook to Workspace* → set `SLACK_WEBHOOK_URL`.
* **Bot token:** add the `chat:write` scope → install to workspace → invite the
  bot to the channel (`/invite @yourbot`) → set `SLACK_BOT_TOKEN` and
  `SLACK_CHANNEL_ID`.

### 5. Configure your environment

```bash
cp .env.example .env
$EDITOR .env
```

`.env.example` documents every variable inline. `.env` is gitignored.

### 6. Verify

```bash
desk doctor
```

This prints your trade mode, both safety gates, redacted key status, the
resolved data and execution transports, and a warning for every missing piece.
It never prints a secret value.

### 7. First run

```bash
desk scan               # technical signals across the universe
desk trade --dry-run    # full pipeline, prints decisions, places nothing
```

---

## Kraken CLI (optional)

[krakenfx/kraken-cli](https://github.com/krakenfx/kraken-cli) is Kraken's
official MIT-licensed, single-binary, zero-dependency CLI. It's supported here
as an alternative transport for both market data and execution.

```bash
curl --proto '=https' --tlsv1.2 -LsSf \
  https://github.com/krakenfx/kraken-cli/releases/latest/download/kraken-cli-installer.sh | sh
kraken status && kraken ticker BTCUSD
```

**Why two transports?**

* **CCXT** gives multi-venue breadth — Crypto.com, Binance, Bybit, OKX, Kraken
  behind one interface, with spread-based order routing.
* **Kraken CLI** gives a zero-credential quick start (public market data needs
  no API key) and a first-party paper sandbox where `kraken paper buy` becomes
  `kraken order buy` when you go live.

Enable it in `config/config.yaml`:

```yaml
data:
  market_source: "auto"        # kraken_cli if installed, else ccxt
execution:
  backend: "kraken_cli"        # paper | ccxt | kraken_cli
```

Full command mapping and safety notes: [docs/KRAKEN_CLI.md](docs/KRAKEN_CLI.md).

---

## Execution backend matrix

The broker is chosen by `execution.backend` crossed with `TRADE_MODE`:

| `execution.backend` | `TRADE_MODE=paper` | `TRADE_MODE=live` |
| --- | --- | --- |
| `paper` (default) | Simulated fills | Simulated fills — by design |
| `ccxt` | Simulated fills | **Real CCXT orders** (needs `LIVE_TRADING_CONFIRM`) |
| `kraken_cli` | `kraken paper buy` | **`kraken order buy` — real money** (needs `LIVE_TRADING_CONFIRM`) |

Any failure to construct a live broker falls back to paper rather than crashing.

---

## How scoring works

The **technical score** is the baseline. It is the only thing that can create a
trading opportunity.

The **qualitative layer** (Perplexity Sonar) is **veto-only**. It can lower a
score or block a trade outright. It can never raise one.

Why: a Sonar research score cannot be replayed historically, so it cannot be
backtested. Any weight you give it is weight you cannot validate. At 40% —
the original Notion plan's blend — nearly half your decision function would be
unfalsifiable. So:

| Rule | Behaviour |
| --- | --- |
| **Hard cap** | Qualitative influence is clamped to **15%** in code (`MAX_QUALITATIVE_WEIGHT`). A config asking for more is clamped and logged, not honoured. |
| **No upside** | Sonar confidence at or above the technical score is a no-op. Bullish news cannot manufacture a setup the price action doesn't support. |
| **Bounded penalty** | `penalty = 0.15 × (technical − qualitative)`. Worst case, a perfect 10.0 setup can only be dragged to 8.5. |
| **Absence ≠ bearish** | When Sonar is unconfigured, unavailable, or budget-degraded, the layer is **ignored entirely**. A fallback score never penalises and never vetoes. |
| **Hard vetoes** | Confidence ≤ 3.0, regulatory risk `high`/`severe`/`critical`, or wash-trading `high`/`likely`/`suspected`/`confirmed` force SKIP regardless of technicals. |

Worked example — technical 8.0, Sonar 2.0, no veto labels:

```
penalty     = 0.15 × (8.0 − 2.0) = 0.90
final_score = 8.0 − 0.90         = 7.10  → ACT (just barely)
```

Same technicals, but Sonar also flags suspected wash trading:

```
final_score = 7.10, action = SKIP   (hard veto overrides the score)
```

This keeps the AI in the role it's actually good at — spotting reasons *not* to
take a trade — and out of the role it's bad at, which is telling you a trade is
good.

---

## Configuration reference

### `config/config.yaml`

| Key | Default | Meaning |
| --- | --- | --- |
| `universe.top_n` | `30` | Top N coins by CMC market cap considered daily |
| `universe.watchlist` | `[BTC, ETH, SOL]` | Always included regardless of rank |
| `universe.blocklist` | stablecoins | Never traded even if in range |
| `universe.quote_currency` | `USD` | Quote leg used to build pairs |
| `venues.enabled` | 5 venues | Venues considered, in routing priority order |
| `venues.ohlcv_timeframe` | `1h` | Candle timeframe feeding the indicators |
| `venues.ohlcv_limit` | `300` | Candles fetched per symbol (indicator warm-up) |
| `data.market_source` | `ccxt` | `ccxt` \| `kraken_cli` \| `auto` |
| `indicators.rsi_period` | `14` | RSI lookback |
| `indicators.rsi_oversold` / `rsi_overbought` | `30` / `70` | RSI thresholds |
| `indicators.macd_fast/slow/signal` | `12/26/9` | MACD periods |
| `indicators.bollinger_period` / `bollinger_std` | `20` / `2.0` | Band settings |
| `indicators.ema_fast` / `ema_slow` | `9` / `21` | EMA cross periods |
| `indicators.atr_period` | `14` | ATR lookback (drives stop sizing) |
| `indicators.volume_zscore_period` | `20` | Volume z-score window |
| `technical_weights.*` | sums to 1.0 | Per-rule contribution to the 0–10 technical score |
| `aggregate.technical_weight` | `0.85` | Technical score is the baseline |
| `aggregate.qualitative_weight` | `0.15` | Max downward drag from Sonar. **Hard-capped at 0.15 in code**; larger values are clamped and logged |
| `aggregate.veto_confidence_at_or_below` | `3.0` | Sonar confidence at or below this forces SKIP |
| `aggregate.veto_regulatory_risk_levels` | `[high, severe, critical]` | Regulatory labels that force SKIP |
| `aggregate.veto_wash_trading_levels` | `[high, likely, suspected, confirmed]` | Wash-trading labels that force SKIP |
| `aggregate.act_threshold` | `7.0` | Final score at or above this → ACT |
| `aggregate.watch_threshold` | `4.0` | At or above this → WATCH, below → SKIP |
| `qualitative.model` | `sonar` | Sonar model used for the overlay |
| `qualitative.timeout_seconds` | `30` | Per-request timeout |
| `qualitative.max_retries` | `3` | Retry budget on transient errors |
| `qualitative.cache_ttl_seconds` | `3600` | Disk cache TTL (cache hits cost $0) |
| `qualitative.neutral_score` | `5.0` | Fallback score when Sonar is unavailable |
| `execution.backend` | `paper` | `paper` \| `ccxt` \| `kraken_cli` |
| `execution.paper.starting_equity_usd` | `10000` | Simulated starting equity |
| `execution.paper.slippage_bps` | `5` | Simulated slippage |
| `execution.paper.taker_fee_bps` | `7` | Simulated taker fee |
| `execution.live.prefer_tight_spread` | `true` | Route to the tightest-spread venue |
| `reporting.daily_report_hour_utc` | `22` | Daily digest hour |
| `reporting.weekly_report_weekday` | `sun` | Weekly report day |

### `config/risk_rules.yaml`

| Key | Default | Meaning |
| --- | --- | --- |
| `daily_loss_cap_pct` | `0.05` | Daily loss that blocks new entries for the rest of the day |
| `max_drawdown_pct` | `0.15` | Drawdown from equity peak that blocks new entries |
| `max_concurrent_positions` | `5` | Hard cap on simultaneous open positions |
| `max_trades_per_day` | `10` | Hard cap on new entries per UTC day |
| `risk_per_trade_pct_min` / `_max` | `0.01` / `0.02` | Per-trade risk band (sizing is clamped to it) |
| `atr_stop_multiple` | `1.5` | Stop distance = ATR × this |
| `take_profit_r_multiple` | `2.0` | Take-profit at 2R (2:1 reward:risk) |
| `symbol_allowlist` | `[]` | Empty = derive from the universe |
| `cooldown_minutes_per_symbol` | `60` | Minimum gap between entries on one symbol |
| `min_notional_usd` | `10` | Below this, the trade is skipped entirely |
| `max_position_notional_usd` | `2000` | Hard cap per position |
| `max_data_staleness_minutes` | `30` | Older market data blocks entries |

### `config/pricing.yaml`

Pricing rows, `as_of` dates, and budgets. See [Cost tracking](#cost-tracking).

### `config/schedule.yaml`

Cron wiring for the scheduler. See [Scheduled operation](#scheduled-operation).

---

## Environment variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `TRADE_MODE` | no | `paper` | `paper` or `live`; anything else → `paper` |
| `LIVE_TRADING_CONFIRM` | for live | *(empty)* | Must be exactly `I_UNDERSTAND_THE_RISK` |
| `PERPLEXITY_API_KEY` | no | *(empty)* | Sonar qualitative overlay |
| `PERPLEXITY_MODEL` | no | `sonar` | Sonar model name |
| `COINMARKETCAP_API_KEY` | no | *(empty)* | Universe construction |
| `CRYPTOCOM_API_KEY` / `_SECRET` | no | *(empty)* | Crypto.com venue |
| `BINANCE_API_KEY` / `_SECRET` | no | *(empty)* | Binance venue |
| `BYBIT_API_KEY` / `_SECRET` | no | *(empty)* | Bybit venue |
| `OKX_API_KEY` / `_SECRET` / `_PASSWORD` | no | *(empty)* | OKX venue |
| `KRAKEN_API_KEY` / `_SECRET` | no | *(empty)* | Kraken venue via CCXT |
| `KRAKEN_CLI_BIN` | no | *(auto)* | Path to the `kraken` binary; blank = search `PATH` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | no | *(empty)* | Telegram alerts |
| `SLACK_WEBHOOK_URL` | no | *(empty)* | Slack alerts (webhook style) |
| `SLACK_BOT_TOKEN` / `SLACK_CHANNEL_ID` | no | *(empty)* | Slack alerts (bot style) |
| `DESK_CONFIG_DIR` | no | `config` | YAML config directory |
| `DESK_DB_PATH` | no | `data/desk.sqlite3` | SQLite database path |
| `DESK_CACHE_DIR` | no | `data/cache` | Response cache directory |
| `DESK_LOG_LEVEL` | no | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `DESK_LOG_JSON` | no | `true` | JSON lines vs human-readable logs |

---

## Usage

### `desk doctor`

```
       Trade mode & safety gates
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ Check                        ┃ Value ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━┩
│ TRADE_MODE (normalized)      │ paper │
│ Live confirmation phrase set │ False │
│ Live trading allowed         │ False │
│ Kill switch active           │ False │
└──────────────────────────────┴───────┘
                  Transports
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┓
┃ Component                       ┃ Status    ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━┩
│ Market data source (configured) │ ccxt      │
│ Market data source (resolved)   │ ccxt      │
│ Execution backend               │ paper     │
│ Kraken CLI binary               │ not found │
└─────────────────────────────────┴───────────┘
```

### Other commands

| Command | What it does |
| --- | --- |
| `desk universe` | Print today's trading universe |
| `desk scan` | Technical signals table for the whole universe |
| `desk scan --symbol BTC/USD` | Restrict the scan to one symbol |
| `desk analyze BTC/USD` | Full technical + Sonar decision for one symbol |
| `desk trade --dry-run` | One full pipeline pass, prints decisions, places nothing |
| `desk trade --live-pass` | One full pipeline pass that actually submits to the configured broker |
| `desk positions` | Open and recently closed positions |
| `desk perf` | Performance metrics including cost-adjusted PnL |
| `desk report` / `desk report --weekly` | Generate and send the digest |
| `desk backtest BTC/USD --timeframe 1h --days 180` | Historical backtest, no Sonar calls |
| `desk costs` | Spend, budgets, cache savings, run-rate projection |
| `desk costs estimate` | Forward estimate from your schedule config |
| `desk run` | Start the scheduler (long-running) |
| `desk killswitch-status` | Read-only kill switch state |
| `desk notify-test` | Send a test message to every configured notifier |

> `desk trade --live-pass` still obeys `TRADE_MODE`. In paper mode it submits to
> the paper broker — the flag controls dry-run vs submit, not paper vs live.

---

## Scheduled operation

```bash
desk run
```

Default cadence from `config/schedule.yaml` (all times UTC):

| Job | Cron | Purpose |
| --- | --- | --- |
| `scan_market` | `0 * * * *` | Rebuild the universe, refresh market data |
| `run_signals` | `5 * * * *` | Compute signals and act on decisions |
| `manage_positions` | `*/5 * * * *` | Stop-loss / take-profit monitoring |
| `daily_report` | `0 22 * * *` | Daily performance digest |
| `weekly_research` | `0 23 * * 0` | Weekly performance report |
| `heartbeat` | `0 * * * *` | Liveness log line |

Entry-generating jobs check the kill switch before running; position management
and exits keep running regardless.

### Docker

```bash
docker compose up -d
docker compose logs -f --tail=200
docker compose down
```

The compose file mounts `data/` and `control/` as volumes, so your SQLite
history and your kill switch survive container restarts and live on the host
where you can reach them.

---

## Notifications

Both channels are **strictly outbound**. This codebase contains no webhook
server, no slash-command handler, and no inbound control path of any kind.
Nothing sent to Slack or Telegram can place, cancel, size, or approve an order.
The only external control surface is the kill-switch file on disk.

What gets sent: daily digest, high-conviction signal alerts, position
opened/closed, risk-gate rejection summaries, kill-switch state changes, weekly
performance report, and budget threshold warnings.

Test your wiring:

```bash
desk notify-test
```

---

## Cost tracking

Every billable event — each Sonar call, each CoinMarketCap call, each order fee
— is priced from `config/pricing.yaml` and written to the `api_costs` table with
its token/request/credit units and an `as_of`-stamped unit price. Cache hits are
recorded explicitly at $0 so you can see what caching saves you.

```
$ desk costs
                         Budget status
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┓
┃ Metric                               ┃ Value                ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━┩
│ Spend today                          │ $0.00 / $12.00 (0%)  │
│ Spend this month                     │ $0.00 / $240.00 (0%) │
│ CMC credits this month               │ 0 / 10000 (0%)       │
│ Cache-hit savings (avoided spend)    │ $0.0000              │
│ Projected month-end spend (run-rate) │ $0.00                │
└──────────────────────────────────────┴──────────────────────┘
```

Other views: `desk costs --breakdown symbol`, `desk costs --since 2026-07-01 --json`,
and `desk costs estimate` (forward projection from your schedule, shown against
the Notion plan's $215–$255/mo baseline).

**Budget guardrails**, configured in `config/pricing.yaml`:

* **80% soft threshold** — warn and send one alert per day.
* **100% hard threshold** — the Sonar overlay degrades to the neutral 5.0 score
  and CoinMarketCap falls back to cache. **Trading itself keeps running,
  technical-only.** Budget exhaustion must never silently halt your positions,
  and it must never silently overspend either.

Performance reporting shows intelligence cost per signal, intelligence cost per
closed trade, and net PnL after both exchange fees and API spend — so a strategy
that's profitable before API costs but not after is immediately visible.

Full detail, including how to update prices without touching code:
[docs/COSTS.md](docs/COSTS.md).

---

## Backtesting

```bash
desk backtest BTC/USD --timeframe 1h --days 180
```

The backtester replays historical OHLCV through the *same* indicator and
technical-signal code the live path uses, and applies the *same* risk sizing.
It makes **no Sonar calls** — qualitative scores aren't reproducible historically,
so including them would be look-ahead bias.

Reading the output:

| Metric | What it tells you |
| --- | --- |
| Total return vs buy & hold | Did the strategy beat doing nothing? If not, stop here. |
| Win rate | % of closed trades that were profitable. Alone it means little. |
| Profit factor | Gross wins ÷ gross losses. Below 1.0 loses money. Above 1.5 is respectable. |
| Expectancy (R) | Average R-multiple per trade. **This is the number that matters.** Negative = the strategy is broken regardless of win rate. |
| Max drawdown | Peak-to-trough. Ask yourself honestly whether you'd hold through it. |
| Sharpe (daily) | Return per unit of volatility. |
| Trade count | Under ~30 trades, none of the above is statistically meaningful. |

A backtest is a filter for bad ideas, not evidence of a good one. Fees and
slippage are modelled but real fills will be worse.

---

## Going live

Do not skip steps here.

**Recommended bar before risking real money:**

* [ ] **≥ 50 closed paper trades.** Below that the sample is noise.
* [ ] **Positive expectancy** across those trades, after fees and API costs.
* [ ] Backtest over ≥ 6 months beats buy & hold on the same period.
* [ ] Max drawdown in paper is one you'd actually tolerate in real money.
* [ ] Paper results are directionally consistent with the backtest. Large
      divergence means your fill model is wrong.
* [ ] Reviewed every rejection reason in the logs — the gate should be blocking
      trades for reasons you agree with.
* [ ] Exchange API keys are trade-only, withdrawals disabled, IP allowlisted.
* [ ] You've tested the kill switch end to end and confirmed entries stop.
* [ ] Alerts are wired and you've received a real one.
* [ ] Position sizing set to the *minimum* meaningful size, not your target size.

**The two-gate procedure:**

```bash
# 1. Choose your live backend
$EDITOR config/config.yaml     # execution.backend: ccxt   (or kraken_cli)

# 2. Both gates, together, deliberately
export TRADE_MODE=live
export LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK

# 3. Confirm the system agrees before you start it
desk doctor                    # "Live trading allowed" must read True

# 4. Start with a single pair and the smallest size you can place
desk run
```

Start with **one** pair (BTC/USD), one position, minimum size. Expand only after
weeks of live behaviour matching paper behaviour.

---

## Kill switch

```bash
touch control/KILL_SWITCH      # halt all new entries; exits still run
rm control/KILL_SWITCH         # resume
desk killswitch-status         # check current state
```

The application only reads this file. It will never create or delete it — which
means no bug, bad deploy, or compromised bot token can turn your halt switch
off. If you're running in Docker, `control/` is a host-mounted volume, so the
switch works from the host even if the container is misbehaving.

---

## Costs

From the Notion plan, for reference:

| Component | Cost/mo | Notes |
| --- | --- | --- |
| Perplexity Max subscription | $200 | Intelligence layer, models, Tasks |
| Perplexity Sonar API (est.) | $5–$15 | ~30 daily scans + 4 weekly reports |
| Perplexity Agent API (est.) | $5–$20 | Finance Search + web search |
| CoinMarketCap API | $0 | Free tier, 10K credits/mo |
| Crypto.com Exchange API | $0 | Free (exchange trading fees apply) |
| Binance Exchange API | $0 | Free (exchange trading fees apply) |
| Hosting (VPS / NAS) | $5–$20 | 24/7 scheduler |
| **Total** | **$215–$255/mo** | |

Exchange trading fees (~0.1% taker) exceed the entire intelligence stack once
you're doing about $20,000/mo in volume. Run `desk costs estimate` for a figure
computed from *your* actual schedule and universe size.

---

## Project layout

```
pplx-crypto-desk/
├── config/
│   ├── config.yaml            # universe, venues, indicators, weights, thresholds
│   ├── risk_rules.yaml        # hard risk limits
│   ├── pricing.yaml           # API prices (as_of dated) + budgets
│   └── schedule.yaml          # cron wiring
├── control/                   # KILL_SWITCH lives here (operator-owned)
├── data/                      # SQLite database + response cache
├── docs/
│   ├── ARCHITECTURE.md
│   ├── RUNBOOK.md
│   ├── COSTS.md
│   ├── KRAKEN_CLI.md
│   └── SLACK_SETUP.md
├── src/desk/
│   ├── config.py              # env settings + YAML loading
│   ├── cli.py                 # Typer CLI
│   ├── jobs.py                # scheduled job bodies
│   ├── scheduler.py           # APScheduler wiring
│   ├── data/                  # CMC, CCXT, Kraken CLI, universe
│   ├── signals/               # indicators, technical, Sonar, aggregation
│   ├── risk/                  # kill switch, pre-trade gate, sizing
│   ├── execution/             # broker protocol, paper, live, kraken_cli, router
│   ├── portfolio/             # SQLite store, position lifecycle, metrics
│   ├── costs/                 # pricing table, cost meter, budgets
│   ├── reporting/             # markdown reports, notifiers, Slack blocks
│   └── backtest/              # historical replay engine
└── tests/                     # offline test suite, zero network calls
```

---

## Development

```bash
make check      # ruff + black --check + mypy + pytest
make fmt        # black
make test       # pytest with coverage
make type       # mypy
make hooks      # install the pre-push hook (do this once, after make install)
```

Tests never touch the network. Subprocess calls and HTTP clients are mocked.

### Pre-push hook

GitHub Free does not allow branch protection or rulesets on **private** repos,
so CI cannot block a bad push server-side. `make hooks` installs a `pre-push`
hook that runs the same four gates CI runs — ruff, black, mypy, pytest — plus a
tripwire that refuses to push if a `.env`, `*.sqlite3`, `KILL_SWITCH`, or key
file has been accidentally tracked.

```bash
make hooks
```

It only fires when you push to `main`, reports every failing gate (not just the
first), and can be bypassed deliberately with `git push --no-verify`.

Being client-side, it protects against mistakes rather than intent. For
server-enforced rules you'd need GitHub Pro (~$4/mo), which unlocks rulesets on
private repos — at which point require the `test (3.11)` and `test (3.12)`
checks on `main`.

---

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Live trading allowed: False` with `TRADE_MODE=live` | Confirmation phrase missing or misspelled | Set `LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK` exactly |
| All qualitative scores are 5.0 | No Perplexity key, or budget hard threshold hit | Set `PERPLEXITY_API_KEY`, or check `desk costs` |
| Universe only contains your watchlist | No CoinMarketCap key | Set `COINMARKETCAP_API_KEY` |
| Every entry blocked, no obvious reason | Kill switch file present | `desk killswitch-status`, then `rm control/KILL_SWITCH` |
| "Market data stale" rejections | Scheduler not running, or venue unreachable | Check `desk run` logs; raise `max_data_staleness_minutes` if your timeframe is long |
| "Symbol not in allowlist" | Symbol outside the universe | Add it to `universe.watchlist` or `risk.symbol_allowlist` |
| Position size is 0 | Below `min_notional_usd`, or equity too small for the risk band | Lower `min_notional_usd` or raise equity |
| `Kraken CLI binary not found` | Not installed, or not on `PATH` | Run the installer one-liner, or set `KRAKEN_CLI_BIN` |
| Slack alerts silent | Bot not invited to the channel | `/invite @yourbot`, then `desk notify-test` |
| Live orders rejected by the exchange | Key lacks trade permission, or IP not allowlisted | Re-check key permissions; withdrawals must stay off |
| Costs climbing faster than expected | Cache TTL too short, or universe too large | Raise `qualitative.cache_ttl_seconds`, lower `universe.top_n` |

---

## Disclaimer

This software involves real financial risk.

* **Crypto markets are highly volatile.** Backtested strategies routinely fail
  in live conditions.
* **API keys are sensitive.** Never commit them. Use environment variables.
* **Start small.** Paper trade first, then a position under $500 to validate.
* **Tax implications.** Automated trading generates many taxable events in most
  jurisdictions, including Norway.
* **No guarantees.** This system improves information quality and execution
  discipline. It does not predict the market. Markets can remain irrational
  longer than you can remain solvent.
* **Nothing here is financial advice.** You are solely responsible for every
  order this software places on your behalf.

**Critical safety rule:** disable withdrawal permissions on every exchange API
key. Read and trade only. The system should never be capable of moving funds off
an exchange.

## License

MIT — see [LICENSE](LICENSE).
