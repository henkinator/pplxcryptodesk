# Runbook

## Daily

```bash
desk positions      # what's open
desk perf           # expectancy, drawdown, net-of-cost PnL
desk costs          # spend vs budget, run-rate projection
```

Skim the scheduler logs for `risk_gate_rejected` entries. The gate should be
blocking trades for reasons you agree with. If it's blocking everything, or
blocking nothing, something is wrong.

## Weekly

```bash
desk report --weekly
```

Check that paper results still resemble the backtest. Persistent divergence
means the fill model (slippage, fees) is wrong, not that the market is unusual.

## Emergency stop

```bash
touch control/KILL_SWITCH
```

Effective immediately for new entries. Open positions continue to be managed and
exits still fire — this is deliberate. A halt switch that traps you in positions
is not a safety feature.

Verify:

```bash
desk killswitch-status
```

Resume:

```bash
rm control/KILL_SWITCH
```

Under Docker, `control/` is a host volume, so this works from the host even if
the container is unresponsive.

## Incidents

### "Everything is blocked"

1. `desk killswitch-status` — is the file there?
2. `desk perf` — did the daily loss cap or drawdown limit trip? Both are
   intentional and both reset (daily cap at UTC midnight; drawdown when equity
   recovers).
3. Check logs for `stale` — if the scheduler stopped, every symbol goes stale
   and blocks.

### "No signals at all"

`desk scan` directly. Empty universe means the CMC key is missing or rate
limited. Signals present in `scan` but no trades means the risk gate is
rejecting; the reasons are in the logs.

### "Sonar scores are all 5.0"

Either no `PERPLEXITY_API_KEY`, or the hard budget threshold has been hit. Check
`desk costs`. This is degraded operation, not failure — technical-only trading
continues.

### "Live orders rejected"

Check, in order: key has trade permission; server IP is allowlisted; withdrawals
are off (they should be, and that's not the cause, but verify while you're
there); sufficient balance; symbol is actually listed on that venue.

### Container won't start

```bash
docker compose logs --tail=200
```

Most common causes: malformed `.env`, unwritable `data/` volume, or a YAML
syntax error in `config/`.

## Restore

State is `data/desk.sqlite3`. Back it up on a schedule:

```bash
sqlite3 data/desk.sqlite3 ".backup 'backups/desk-$(date +%F).sqlite3'"
```

To restore, stop the service, replace the file, restart. Verify with
`desk positions` and `desk perf` before re-enabling entries — and consider
leaving the kill switch on until you've confirmed the state looks right.

## Changing risk limits

Edit `config/risk_rules.yaml` and restart. There is no hot reload, deliberately:
risk limits changing under a running strategy is how accidents happen.

Tighten freely. Loosen only with a written reason and a paper-trading period
afterwards.
