# Cost tracking

Every billable event is priced, recorded, and budgeted. The goal is that you can
always answer two questions: *what have I spent?* and *is this strategy still
profitable after I've paid for the intelligence?*

## Pricing table

Prices live in `config/pricing.yaml`, seeded from the Notion plan. Each row
carries an `as_of` date so you can tell when a price was last verified.

| Service | Input $/1M | Output $/1M | Request fee | Notes |
|---|---|---|---|---|
| Sonar | $1 | $1 | $5–$12 / 1K | Fast price checks, headlines |
| Sonar Pro | $3 | $15 | $6–$14 / 1K | Multi-source analysis, sentiment |
| Sonar Reasoning Pro | $2 | $8 | $6–$14 / 1K | Strategy reasoning, correlation |
| Sonar Deep Research | $2 | $8 | $5 / search query | Weekly deep dives |
| Agent API — finance search | — | — | $0.005 / invocation | Structured financial data |
| Agent API — web search | — | — | $0.005 / invocation | |
| Agent API — code sandbox | — | — | $0.03 / session | 20-min billing window |
| CoinMarketCap | — | — | credit-based | Free tier: 10,000 credits/mo |
| Exchange fees | — | — | configurable bps | Per-venue taker/maker |

For token-priced Sonar models the estimator takes the greater of the computed
token cost and the low end of the request-fee band, prorated per request — a
conservative floor rather than an optimistic one.

### Updating prices without touching code

Edit `config/pricing.yaml` and bump the `as_of` date:

```yaml
pricing:
  perplexity_sonar_pro:
    as_of: "2026-08-01"
    input_usd_per_million_tokens: 3.0
    output_usd_per_million_tokens: 15.0
    request_fee_usd_per_1k_low: 6.0
    request_fee_usd_per_1k_high: 14.0
```

Any row or key you omit falls back to the code defaults, so a partial override
file is fine. Services present only in the YAML are picked up too.

## The ledger

`CostMeter` writes every event to the SQLite `api_costs` table:

| Column | Meaning |
|---|---|
| `timestamp` | When the call happened |
| `provider` | `perplexity`, `coinmarketcap`, `exchange`, ... |
| `service` | Specific model or endpoint |
| `operation` | What was being done |
| `units` | Tokens in/out, requests, credits (JSON) |
| `unit_cost_usd` | Price applied |
| `cost_usd` | Estimated spend (0.00 for cache hits) |
| `cache_hit` | Whether this was served from cache |
| `symbol` | Attribution for per-symbol breakdowns |
| `run_id` | Links costs to a pipeline run |

Cache hits are recorded explicitly at $0 rather than skipped, so
`desk costs` can show you what caching is actually saving.

Accounting failures are caught and logged, never raised. A broken ledger must
never break trading.

## Budgets

```yaml
budgets:
  monthly_usd_budget: 240.0
  daily_usd_budget: 12.0
  cmc_monthly_credit_budget: 10000
  soft_threshold_pct: 0.80
  hard_threshold_pct: 1.00
```

* **Soft (80%)** — logs a warning and sends one alert per day. Nothing changes
  functionally.
* **Hard (100%)** — the Sonar overlay degrades to the neutral 5.0 score and
  CoinMarketCap falls back to cache.

**Trading does not stop at the hard threshold.** It continues technical-only.
Halting a running strategy because a research budget ran out would be a worse
outcome than running it with less context — and silently overspending would be
worse than both.

## CLI

```bash
desk costs                              # today, this month, budgets, run-rate
desk costs --breakdown symbol           # cost attributed per symbol
desk costs --since 2026-07-01 --json    # machine-readable export
desk costs estimate                     # forward projection from your schedule
```

`desk costs estimate` reads `config/schedule.yaml` and `universe.top_n`,
computes what your configured cadence will cost per day and per month, and
displays it next to the Notion plan's $215–$255/mo reference baseline.

## Worked example

Universe of 30 symbols, `run_signals` hourly, Sonar (not Pro), 1-hour cache TTL:

```
24 runs/day x 30 symbols            = 720 Sonar calls/day
720 x $0.005 (request-fee floor)    = $3.60/day
$3.60 x 30                          = $108/month
```

Add ~$0 for CoinMarketCap on the free tier and $5–$20 for hosting, and you land
under the Notion plan's $215–$255 band — most of which is the $200 Perplexity
Max subscription itself.

Halving the cadence to every two hours, or trimming the universe to 15 symbols,
halves the Sonar line. Raising `qualitative.cache_ttl_seconds` above the scan
interval means repeat scans of an unchanged symbol cost nothing.

## Cost-adjusted performance

`desk perf` and both reports show:

* Intelligence cost per signal
* Intelligence cost per closed trade
* Exchange fees paid
* **Net PnL after all costs** — fees *and* API spend

That last line is the one that matters. A strategy that's profitable before API
costs and unprofitable after is not a profitable strategy, and this makes that
immediately visible rather than something you discover at the end of the month.
