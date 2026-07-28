# Contributing

## Setup

```bash
make install
source .venv/bin/activate
make hooks      # installs the pre-push gate; do this once
```

`make hooks` points `core.hooksPath` at `.githooks/`. The `pre-push` hook runs
ruff, black, mypy, and pytest before anything reaches `main`, and blocks the
push if a secret or state file has been accidentally tracked. It exists because
GitHub Free cannot enforce branch protection on private repositories.

## Before every commit

```bash
make check      # ruff + black --check + mypy + pytest
```

## Non-negotiable invariants

These are enforced in code and covered by tests. A change that weakens any of
them will not be merged.

1. `TRADE_MODE` defaults to `paper`; any unrecognised value falls back to paper.
2. Live execution requires `TRADE_MODE=live` **and**
   `LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISK`. No bypass, no auto-set.
3. The application never creates or deletes `control/KILL_SWITCH`. Read only.
4. The kill switch blocks entries and never blocks exits.
5. No withdrawal or funding-movement call, on any transport, in any mode.
6. Secrets come from the environment, are never logged, and are never passed as
   CLI arguments.
7. Slack and Telegram are outbound only. No webhook server, no slash commands.
8. Budget exhaustion degrades intelligence (Sonar → neutral score); it must
   never halt position management or block exits.

## Tests

The suite must run offline. Mock `subprocess` and HTTP clients — a test that
touches the network will be rejected.
