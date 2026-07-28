## What changed

<!-- One or two sentences. -->

## Why

<!-- Link the spec, issue, or plan section. -->

## Safety checklist

- [ ] No change weakens the paper-first default (`TRADE_MODE`)
- [ ] No change weakens the live double gate (`LIVE_TRADING_CONFIRM`)
- [ ] The kill switch is still read-only — code never creates or deletes it
- [ ] No withdrawal or funding-movement endpoint is reachable
- [ ] No secret is logged, printed, or passed as a CLI argument
- [ ] Notifications remain strictly outbound (no inbound control path)

## Verification

- [ ] `make check` passes locally
- [ ] New behaviour is covered by offline tests (no network calls)
