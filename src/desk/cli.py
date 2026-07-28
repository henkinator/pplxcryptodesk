"""Typer CLI for pplx-crypto-desk."""

from __future__ import annotations

import json as json_module
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from desk.config import get_app_config, get_settings, redact
from desk.costs.meter import CostMeter
from desk.costs.pricing import load_pricing_table
from desk.data.exchanges import build_gateways
from desk.data.kraken_cli import KrakenCli
from desk.jobs import JobContext, execute_signal, manage_positions, run_signals, scan_market
from desk.jobs import daily_report as job_daily_report
from desk.jobs import weekly_research as job_weekly_research
from desk.logging_setup import configure_logging, get_logger
from desk.portfolio.manager import PortfolioManager
from desk.portfolio.store import Store
from desk.reporting.notifier import build_default_fanout
from desk.risk import kill_switch
from desk.signals.aggregate import MAX_QUALITATIVE_WEIGHT, Action, aggregate_scores
from desk.signals.qualitative import SonarClient
from desk.signals.technical import compute_technical_signal

app = typer.Typer(
    add_completion=False, help="pplx-crypto-desk: paper-first crypto trading automation."
)
costs_app = typer.Typer(add_completion=False, help="Cost tracking, budgets, and forward estimates.")
app.add_typer(costs_app, name="costs")

console = Console()
logger = get_logger("cli")


def _build_context() -> JobContext:
    settings = get_settings()
    config = get_app_config(settings)
    configure_logging(settings.desk_log_level, settings.desk_log_json)
    store = Store(db_path=settings.desk_db_path)
    pricing = load_pricing_table(settings.desk_config_dir)
    notifier = build_default_fanout(settings)
    cost_meter = CostMeter(store=store, pricing=pricing, notifier=notifier)
    return JobContext(settings=settings, config=config, store=store, cost_meter=cost_meter)


@app.command()
def doctor() -> None:
    """Validate environment, config, keys, and connectivity assumptions."""
    settings = get_settings()
    config = get_app_config(settings)

    console.print("[bold]pplx-crypto-desk doctor[/bold]\n")

    table = Table(title="Trade mode & safety gates")
    table.add_column("Check")
    table.add_column("Value")
    table.add_row("TRADE_MODE (normalized)", settings.normalized_trade_mode)
    table.add_row("Live confirmation phrase set", str(settings.live_confirmed))
    table.add_row("Live trading allowed", str(settings.live_trading_allowed))
    active = kill_switch.is_active("control")
    table.add_row("Kill switch active", f"[bold red]{active}[/bold red]" if active else "False")
    console.print(table)

    key_table = Table(title="API keys (redacted)")
    key_table.add_column("Key")
    key_table.add_column("Status")
    key_table.add_row("PERPLEXITY_API_KEY", redact(settings.perplexity_api_key))
    key_table.add_row("COINMARKETCAP_API_KEY", redact(settings.coinmarketcap_api_key))
    for exchange_id in ("cryptocom", "binance", "bybit", "okx", "kraken"):
        key_attr = getattr(settings, f"{exchange_id}_api_key")
        key_table.add_row(f"{exchange_id.upper()}_API_KEY", redact(key_attr))
    key_table.add_row("TELEGRAM_BOT_TOKEN", redact(settings.telegram_bot_token))
    key_table.add_row(
        "SLACK_WEBHOOK_URL / SLACK_BOT_TOKEN",
        redact(settings.slack_webhook_url or settings.slack_bot_token),
    )
    console.print(key_table)

    kraken = KrakenCli(binary=settings.kraken_cli_bin or None)
    kraken_path = kraken.resolve_binary()
    kraken_table = Table(title="Transports")
    kraken_table.add_column("Component")
    kraken_table.add_column("Status")
    kraken_table.add_row("Market data source (configured)", config.data.market_source)
    kraken_table.add_row(
        "Market data source (resolved)", config.data.resolved_source(kraken_path is not None)
    )
    kraken_table.add_row("Execution backend", config.execution.backend)
    kraken_table.add_row("Kraken CLI binary", kraken_path or "[yellow]not found[/yellow]")
    if kraken_path:
        kraken_table.add_row("Kraken CLI version", kraken.version() or "unknown")
        kraken_table.add_row("Kraken CLI reachable", "yes" if kraken.status() is not None else "no")
    console.print(kraken_table)

    warn_table = Table(title="Warnings")
    warn_table.add_column("Message")
    if kraken_path is None and (
        config.data.market_source == "kraken_cli" or config.execution.backend == "kraken_cli"
    ):
        warn_table.add_row(
            "Kraken CLI selected but not installed -> falling back to CCXT / paper. Install:\n"
            "  curl --proto '=https' --tlsv1.2 -LsSf https://github.com/krakenfx/kraken-cli"
            "/releases/latest/download/kraken-cli-installer.sh | sh"
        )
    if not settings.perplexity_api_key:
        warn_table.add_row(
            "Perplexity Sonar not configured -> qualitative score will use neutral fallback (5.0)"
        )
    if not settings.coinmarketcap_api_key:
        warn_table.add_row(
            "CoinMarketCap not configured -> universe will fall back to the watchlist only"
        )
    if not settings.configured_exchanges():
        warn_table.add_row(
            "No exchange API keys configured -> market data calls will be\n"
            "public/unauthenticated only"
        )
    if not (settings.telegram_bot_token or settings.slack_webhook_url or settings.slack_bot_token):
        warn_table.add_row(
            "No notification channel configured -> only console notifications will fire"
        )
    console.print(warn_table)

    console.print(
        "\n[bold yellow]Safety reminder:[/bold yellow] this application NEVER "
        "calls a withdrawal endpoint. "
        "Ensure every exchange API key has withdrawals DISABLED and, where "
        "supported, an IP allowlist configured. "
        f"Config directory: {settings.desk_config_dir} | Universe top_n: {config.universe.top_n}"
    )


@app.command()
def universe() -> None:
    """Print today's trading universe."""
    ctx = _build_context()
    entries = scan_market(ctx)
    table = Table(title="Today's universe")
    table.add_column("Symbol")
    table.add_column("CMC rank")
    table.add_column("Market cap (USD)")
    table.add_column("Venues")
    for entry in entries:
        table.add_row(
            entry.symbol,
            str(entry.cmc_rank) if entry.cmc_rank else "-",
            f"{entry.market_cap_usd:,.0f}" if entry.market_cap_usd else "-",
            ", ".join(entry.venues) or "-",
        )
    console.print(table)


@app.command()
def scan(
    symbol: str | None = typer.Option(None, "--symbol", help="Restrict scan to one symbol.")
) -> None:
    """Print a technical signals table for the universe (or one symbol)."""
    ctx = _build_context()
    symbols = [symbol.upper()] if symbol else None
    results = run_signals(ctx, symbols=symbols)
    table = Table(title="Technical + qualitative signals")
    table.add_column("Symbol")
    table.add_column("Technical")
    table.add_column("Qualitative")
    table.add_column("Final")
    table.add_column("Action")
    table.add_column("Direction")
    for r in results:
        table.add_row(
            r["symbol"],
            f"{r['technical_score']:.1f}",
            f"{r['qualitative_score']:.1f}",
            f"{r['final_score']:.1f}",
            r["action"],
            r["direction"],
        )
    console.print(table)


@app.command()
def analyze(symbol: str) -> None:
    """Full technical + Sonar decision for a single symbol."""
    ctx = _build_context()
    normalized_symbol = symbol.strip().upper()
    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    quote = ctx.config.universe.quote_currency
    if "/" in normalized_symbol:
        base_symbol, _quote = normalized_symbol.split("/", 1)
        market_symbol = normalized_symbol
    else:
        base_symbol = normalized_symbol
        market_symbol = f"{base_symbol}/{quote}"
    ohlcv = pd.DataFrame()
    for gateway in gateways.values():
        frame = gateway.fetch_ohlcv(
            market_symbol,
            timeframe=ctx.config.venues.ohlcv_timeframe,
            limit=ctx.config.venues.ohlcv_limit,
        )
        if not frame.empty:
            ohlcv = frame
            break

    technical = compute_technical_signal(
        base_symbol, ohlcv, ctx.config.indicators, ctx.config.technical_weights
    )
    sonar = SonarClient(
        api_key=ctx.settings.perplexity_api_key,
        model=ctx.settings.perplexity_model,
        timeout_seconds=ctx.config.qualitative.timeout_seconds,
        max_retries=ctx.config.qualitative.max_retries,
        neutral_score=ctx.config.qualitative.neutral_score,
        cost_per_request_usd=ctx.config.qualitative.cost_per_request_usd,
        cache_dir=Path(ctx.settings.desk_cache_dir) / "sonar",
        cache_ttl_seconds=ctx.config.qualitative.cache_ttl_seconds,
        cost_meter=ctx.cost_meter,
    )
    qualitative = sonar.get_signal(base_symbol)
    decision = aggregate_scores(technical, qualitative, ctx.config.aggregate)

    console.print(
        f"[bold]{base_symbol}[/bold] — {decision.action.value} "
        f"({decision.direction.value}), score {decision.final_score:.1f}/10"
    )
    console.print(
        f"  Technical: {decision.technical_score:.1f}  "
        f"Qualitative: {decision.qualitative_score:.1f}"
        f"{' (inactive)' if qualitative.is_fallback else ''}"
    )
    console.print(
        f"  Qualitative penalty: -{decision.qualitative_penalty:.2f} "
        f"(veto-only, capped at {MAX_QUALITATIVE_WEIGHT:.0%})"
    )
    if decision.vetoed:
        console.print("  [bold red]HARD VETO — trade blocked regardless of technicals[/bold red]")
        for reason in decision.veto_reasons:
            console.print(f"    [red]- {reason}[/red]")
    console.print("  Reasons:")
    for reason in decision.reasons:
        console.print(f"    - {reason}")
    if qualitative.summary:
        console.print(f"  Sonar summary: {qualitative.summary}")
    if qualitative.citations:
        console.print("  Citations:")
        for citation in qualitative.citations:
            console.print(f"    - {citation}")


@app.command()
def trade(
    dry_run: bool = typer.Option(
        True, "--dry-run/--live-pass", help="Dry-run prints decisions without submitting orders."
    )
) -> None:
    """Run one full pipeline pass: scan, signal, and (optionally) execute."""
    ctx = _build_context()
    results = run_signals(ctx)
    acted = [r for r in results if r["action"] == Action.ACT.value]
    console.print(
        f"Pipeline pass complete. {len(results)} symbols scored, {len(acted)} at ACT threshold."
    )
    for decision in acted:
        if dry_run:
            console.print(
                f"  [dry-run] Would attempt entry for {decision['symbol']} "
                f"({decision['direction']})"
            )
        else:
            position_id = execute_signal(ctx, decision)
            if position_id is not None:
                console.print(f"  Opened position #{position_id} for {decision['symbol']}")
            else:
                console.print(f"  Entry for {decision['symbol']} blocked or skipped (see logs)")
    manage_positions(ctx)


@app.command()
def positions() -> None:
    """List open and recently closed positions."""
    ctx = _build_context()
    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    table = Table(title="Positions")
    table.add_column("ID")
    table.add_column("Symbol")
    table.add_column("Side")
    table.add_column("Qty")
    table.add_column("Entry")
    table.add_column("Status")
    table.add_column("PnL")
    for p in ctx.store.list_positions():
        table.add_row(
            str(p.id),
            p.symbol,
            p.side,
            f"{p.quantity:g}",
            f"{p.entry_price:,.4f}",
            p.status,
            f"{p.pnl_usd:,.2f}" if p.pnl_usd is not None else "-",
        )
    console.print(table)
    console.print(f"Current equity: ${manager.current_equity():,.2f}")


@app.command()
def perf() -> None:
    """Print portfolio performance metrics, including cost-adjusted PnL."""
    ctx = _build_context()
    manager = PortfolioManager(
        store=ctx.store, starting_equity_usd=ctx.config.execution.paper.starting_equity_usd
    )
    metrics = manager.performance_metrics()
    table = Table(title="Performance metrics")
    table.add_column("Metric")
    table.add_column("Value")
    table.add_row("Total closed trades", str(metrics.total_trades))
    table.add_row("Win rate", f"{metrics.win_rate:.1%}")
    table.add_row("Profit factor", f"{metrics.profit_factor}")
    table.add_row("Expectancy (R)", f"{metrics.expectancy_r:.2f}")
    table.add_row("Total PnL (USD)", f"${metrics.total_pnl_usd:,.2f}")
    table.add_row("Sharpe (daily)", f"{metrics.sharpe_daily:.2f}")
    table.add_row("Total trading fees (USD)", f"${metrics.total_trading_fees_usd:,.2f}")
    table.add_row("Total intelligence cost (USD)", f"${metrics.total_intelligence_cost_usd:,.2f}")
    table.add_row("Intelligence cost / signal", f"${metrics.intelligence_cost_per_signal_usd:,.6f}")
    table.add_row(
        "Intelligence cost / closed trade",
        f"${metrics.intelligence_cost_per_closed_trade_usd:,.4f}",
    )
    table.add_row("Net PnL after ALL costs", f"${metrics.net_pnl_after_costs_usd:,.2f}")
    console.print(table)


@app.command()
def report(
    weekly: bool = typer.Option(
        False, "--weekly", help="Generate the weekly report instead of daily."
    )
) -> None:
    """Generate and print (and send) the daily or weekly report."""
    ctx = _build_context()
    text = job_weekly_research(ctx) if weekly else job_daily_report(ctx)
    console.print(text)


@app.command()
def backtest(
    symbol: str,
    timeframe: str = typer.Option("1h", "--timeframe"),
    days: int = typer.Option(180, "--days"),
) -> None:
    """Backtest a symbol over historical OHLCV data (no Sonar calls)."""
    from desk.backtest.engine import BacktestEngine

    ctx = _build_context()
    symbol = symbol.upper()
    gateways = build_gateways(ctx.settings, ctx.config.venues.enabled)
    quote = ctx.config.universe.quote_currency
    market_symbol = f"{symbol}/{quote}"

    bars_needed = max(int(days * 24 / max(_timeframe_hours(timeframe), 1e-6)), 50)
    ohlcv = pd.DataFrame()
    for gateway in gateways.values():
        frame = gateway.fetch_ohlcv(
            market_symbol, timeframe=timeframe, limit=min(bars_needed, 1000)
        )
        if not frame.empty:
            ohlcv = frame
            break

    if ohlcv.empty:
        console.print(
            f"[yellow]No OHLCV data available for {market_symbol} (no exchange keys/connectivity). "
            "Backtest requires historical data from a reachable venue.[/yellow]"
        )
        raise typer.Exit(code=0)

    engine = BacktestEngine(
        indicators_cfg=ctx.config.indicators,
        weights_cfg=ctx.config.technical_weights,
        risk_cfg=ctx.config.risk,
        starting_equity_usd=ctx.config.execution.paper.starting_equity_usd,
        slippage_bps=ctx.config.execution.paper.slippage_bps,
        taker_fee_bps=ctx.config.execution.paper.taker_fee_bps,
    )
    result = engine.run(symbol, ohlcv)

    table = Table(title=f"Backtest: {symbol} ({timeframe}, {days}d)")
    table.add_column("Metric")
    table.add_column("Value")
    table.add_row("Final equity", f"${result.final_equity:,.2f}")
    table.add_row("Total return", f"{result.total_return_pct:.2%}")
    table.add_row("Buy & hold return", f"{result.buy_hold_return_pct:.2%}")
    table.add_row("Total trades", str(result.total_trades))
    table.add_row("Win rate", f"{result.win_rate:.1%}")
    table.add_row("Profit factor", f"{result.profit_factor}")
    table.add_row("Max drawdown", f"{result.max_drawdown_pct:.2%}")
    console.print(table)


def _timeframe_hours(timeframe: str) -> float:
    unit = timeframe[-1]
    value = float(timeframe[:-1])
    return {"m": value / 60, "h": value, "d": value * 24}.get(unit, value)


@app.command()
def run() -> None:
    """Start the scheduler (long-running foreground process)."""
    from desk.scheduler import run_scheduler

    ctx = _build_context()
    console.print(
        f"Starting scheduler in {ctx.settings.normalized_trade_mode.upper()} mode. "
        "Press Ctrl+C to stop."
    )
    run_scheduler(ctx)


@app.command(name="killswitch-status")
def killswitch_status() -> None:
    """Print the current kill switch state (read-only)."""
    active = kill_switch.is_active("control")
    path = kill_switch.kill_switch_path("control")
    if active:
        console.print(
            f"[bold red]KILL SWITCH ACTIVE[/bold red] at {path}. "
            "New entries are blocked; exits still allowed."
        )
    else:
        console.print(f"Kill switch inactive ({path} does not exist). Trading proceeds normally.")


@app.command(name="notify-test")
def notify_test() -> None:
    """Send a test message to every configured notifier and report results."""
    settings = get_settings()
    fanout = build_default_fanout(settings)
    results = fanout.send(
        "pplx-crypto-desk notify-test: this is a test message from `desk notify-test`."
    )
    table = Table(title="Notifier test results")
    table.add_column("Channel")
    table.add_column("Result")
    for name, ok in results.items():
        table.add_row(name, "[green]OK[/green]" if ok else "[red]FAILED[/red]")
    console.print(table)


# --- costs subcommands -------------------------------------------------------


@costs_app.callback(invoke_without_command=True)
def costs_main(
    ctx_typer: typer.Context,
    breakdown: str | None = typer.Option(
        None, "--breakdown", help="Group by 'symbol' instead of provider/service."
    ),
    since: str | None = typer.Option(None, "--since", help="ISO date, e.g. 2026-07-01."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable JSON export."),
) -> None:
    """Spend this month/today, by provider/service, cache savings, budget %,
    and projected month-end spend."""
    if ctx_typer.invoked_subcommand is not None:
        return
    ctx = _build_context()
    since_dt = datetime.fromisoformat(since).replace(tzinfo=UTC) if since else None
    rows = ctx.store.list_api_costs(since=since_dt)
    budget = ctx.cost_meter.budget_status()
    projected = ctx.cost_meter.run_rate_projection()

    if as_json:
        payload = {
            "rows": rows,
            "budget": {
                "month_spend_usd": budget.month_spend_usd,
                "monthly_budget_usd": budget.monthly_budget_usd,
                "day_spend_usd": budget.day_spend_usd,
                "daily_budget_usd": budget.daily_budget_usd,
                "cmc_credits_used_month": budget.cmc_credits_used_month,
                "cmc_credit_budget": budget.cmc_credit_budget,
                "monthly_pct_used": budget.monthly_pct_used,
                "daily_pct_used": budget.daily_pct_used,
            },
            "projected_month_end_usd": projected,
        }
        console.print_json(json_module.dumps(payload, default=str))
        return

    if breakdown == "symbol":
        totals: dict[str, float] = {}
        for row in rows:
            key = row.get("symbol") or "(none)"
            totals[key] = totals.get(key, 0.0) + row["cost_usd"]
        table = Table(title="Cost by symbol")
        table.add_column("Symbol")
        table.add_column("Spend (USD)")
        for symbol, total in sorted(totals.items(), key=lambda kv: -kv[1]):
            table.add_row(symbol, f"${total:,.4f}")
        console.print(table)
        return

    provider_totals: dict[str, float] = {}
    service_totals: dict[str, float] = {}
    cache_savings = 0.0
    for row in rows:
        provider_totals[row["provider"]] = (
            provider_totals.get(row["provider"], 0.0) + row["cost_usd"]
        )
        service_key = row.get("service") or row["provider"]
        service_totals[service_key] = service_totals.get(service_key, 0.0) + row["cost_usd"]
        if row.get("cache_hit"):
            cache_savings += row.get("unit_cost_usd", 0.0)

    table = Table(title="Spend by provider")
    table.add_column("Provider")
    table.add_column("Spend (USD)")
    for provider, total in sorted(provider_totals.items(), key=lambda kv: -kv[1]):
        table.add_row(provider, f"${total:,.4f}")
    console.print(table)

    service_table = Table(title="Spend by service")
    service_table.add_column("Service")
    service_table.add_column("Spend (USD)")
    for service, total in sorted(service_totals.items(), key=lambda kv: -kv[1]):
        service_table.add_row(service, f"${total:,.4f}")
    console.print(service_table)

    budget_table = Table(title="Budget status")
    budget_table.add_column("Metric")
    budget_table.add_column("Value")
    budget_table.add_row(
        "Spend today",
        f"${budget.day_spend_usd:,.2f} / ${budget.daily_budget_usd:,.2f} "
        f"({budget.daily_pct_used:.0%})",
    )
    budget_table.add_row(
        "Spend this month",
        f"${budget.month_spend_usd:,.2f} / ${budget.monthly_budget_usd:,.2f} "
        f"({budget.monthly_pct_used:.0%})",
    )
    budget_table.add_row(
        "CMC credits this month",
        f"{budget.cmc_credits_used_month:.0f} / {budget.cmc_credit_budget:.0f} "
        f"({budget.cmc_pct_used:.0%})",
    )
    budget_table.add_row("Cache-hit savings (avoided spend)", f"${cache_savings:,.4f}")
    budget_table.add_row("Projected month-end spend (run-rate)", f"${projected:,.2f}")
    console.print(budget_table)


@costs_app.command(name="estimate")
def costs_estimate() -> None:
    """Forward-looking estimate from config/schedule.yaml: cadence x
    universe size x model pricing -> cost per day / per month."""
    ctx = _build_context()
    pricing = ctx.cost_meter.pricing

    universe_size = ctx.config.universe.top_n
    signals_job = ctx.config.schedule.get("run_signals")
    runs_per_day = 24 if signals_job and signals_job.enabled else 0
    if signals_job and signals_job.cron.get("hour") not in (None, "*"):
        runs_per_day = 1

    sonar_service = "perplexity_sonar"
    per_call_cost = pricing.estimate(sonar_service, input_tokens=500, output_tokens=300, requests=1)
    sonar_calls_per_day = runs_per_day * universe_size
    sonar_cost_per_day = per_call_cost * sonar_calls_per_day
    sonar_cost_per_month = sonar_cost_per_day * 30

    cmc_calls_per_day = 24  # scan_market hourly
    cmc_credit_budget = pricing.budgets.cmc_monthly_credit_budget

    table = Table(title="Forward cost estimate (from config/schedule.yaml)")
    table.add_column("Item")
    table.add_column("Value")
    table.add_row("Universe size (top_n)", str(universe_size))
    table.add_row("Sonar runs/day (run_signals cadence)", str(runs_per_day))
    table.add_row("Sonar calls/day (runs x universe)", str(sonar_calls_per_day))
    table.add_row("Est. cost per Sonar call", f"${per_call_cost:,.4f}")
    table.add_row("Est. Sonar cost/day", f"${sonar_cost_per_day:,.2f}")
    table.add_row("Est. Sonar cost/month (x30)", f"${sonar_cost_per_month:,.2f}")
    table.add_row("CMC calls/day (scan_market hourly)", str(cmc_calls_per_day))
    table.add_row("CMC free-tier monthly credit budget", str(cmc_credit_budget))
    console.print(table)

    baseline = pricing.reference_baseline
    baseline_table = Table(title="Reference baseline (Notion plan)")
    baseline_table.add_column("Metric")
    baseline_table.add_column("Value")
    baseline_table.add_row(
        "Notion plan monthly estimate",
        f"${baseline.notion_plan_monthly_usd_low:,.0f} - "
        f"${baseline.notion_plan_monthly_usd_high:,.0f}",
    )
    baseline_table.add_row("Our computed monthly estimate", f"${sonar_cost_per_month:,.2f}")
    console.print(baseline_table)


if __name__ == "__main__":
    app()
