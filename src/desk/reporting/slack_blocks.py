"""Slack Block Kit payload builders.

Every function here returns a plain ``dict`` payload suitable for either
`chat.postMessage` (bot token) or an incoming webhook. These payloads are
OUTBOUND ONLY — nothing in this module receives or interprets Slack events.
"""

from __future__ import annotations

from typing import Any


def _section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _header(text: str) -> dict[str, Any]:
    return {"type": "header", "text": {"type": "plain_text", "text": text, "emoji": True}}


def _divider() -> dict[str, Any]:
    return {"type": "divider"}


def daily_digest_blocks(
    date_str: str,
    equity_usd: float,
    daily_pnl_usd: float,
    open_positions: int,
    trades_today: int,
    top_signals: list[dict[str, Any]],
    cost_today_usd: float | None = None,
    budget_remaining_usd: float | None = None,
    net_pnl_after_costs_usd: float | None = None,
) -> dict[str, Any]:
    """Daily performance digest."""
    blocks: list[dict[str, Any]] = [
        _header(f"Daily Digest — {date_str}"),
        _section(
            f"*Equity:* ${equity_usd:,.2f}\n"
            f"*Daily PnL:* ${daily_pnl_usd:,.2f}\n"
            f"*Open positions:* {open_positions}\n"
            f"*Trades today:* {trades_today}"
        ),
        _divider(),
    ]
    if top_signals:
        lines = [
            f"• *{s['symbol']}* — {s['action']} (score {s['final_score']:.1f})"
            for s in top_signals[:5]
        ]
        blocks.append(_section("*Top signals:*\n" + "\n".join(lines)))
    if cost_today_usd is not None:
        cost_lines = [f"*API/exchange cost today:* ${cost_today_usd:,.2f}"]
        if budget_remaining_usd is not None:
            cost_lines.append(f"*Daily budget remaining:* ${budget_remaining_usd:,.2f}")
        if net_pnl_after_costs_usd is not None:
            cost_lines.append(f"*Net PnL after all costs:* ${net_pnl_after_costs_usd:,.2f}")
        blocks.append(_divider())
        blocks.append(_section("*Costs:*\n" + "\n".join(cost_lines)))
    return {"blocks": blocks, "text": f"Daily Digest — {date_str}"}


def high_conviction_signal_blocks(
    symbol: str, direction: str, final_score: float, reasons: list[str]
) -> dict[str, Any]:
    """High-conviction (ACT) signal alert."""
    reason_text = "\n".join(f"• {r}" for r in reasons[:6]) or "No detailed reasons available."
    blocks = [
        _header(f"High-conviction signal: {symbol}"),
        _section(f"*Direction:* {direction}\n*Score:* {final_score:.1f}/10"),
        _section(f"*Reasons:*\n{reason_text}"),
    ]
    return {
        "blocks": blocks,
        "text": f"High-conviction signal: {symbol} ({direction}, {final_score:.1f}/10)",
    }


def position_opened_blocks(
    symbol: str,
    side: str,
    quantity: float,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
) -> dict[str, Any]:
    """Position-opened notification."""
    blocks = [
        _header(f"Position opened: {symbol}"),
        _section(
            f"*Side:* {side}\n*Quantity:* {quantity}\n*Entry:* ${entry_price:,.4f}\n"
            f"*Stop-loss:* ${stop_loss:,.4f}\n*Take-profit:* ${take_profit:,.4f}"
        ),
    ]
    return {"blocks": blocks, "text": f"Position opened: {symbol} {side} x{quantity}"}


def position_closed_blocks(
    symbol: str, exit_price: float, pnl_usd: float, r_multiple: float
) -> dict[str, Any]:
    """Position-closed notification."""
    emoji = "🟢" if pnl_usd >= 0 else "🔴"
    blocks = [
        _header(f"{emoji} Position closed: {symbol}"),
        _section(
            f"*Exit price:* ${exit_price:,.4f}\n*PnL:* ${pnl_usd:,.2f}\n"
            f"*R-multiple:* {r_multiple:.2f}R"
        ),
    ]
    return {"blocks": blocks, "text": f"Position closed: {symbol} PnL ${pnl_usd:,.2f}"}


def risk_gate_rejection_blocks(symbol: str, reasons: list[str]) -> dict[str, Any]:
    """Risk-gate rejection summary."""
    reason_text = "\n".join(f"• {r}" for r in reasons) or "No reasons recorded."
    blocks = [
        _header(f"Risk gate blocked entry: {symbol}"),
        _section(reason_text),
    ]
    return {"blocks": blocks, "text": f"Risk gate blocked entry: {symbol}"}


def budget_alert_blocks(
    monthly_pct_used: float,
    daily_pct_used: float,
    month_spend_usd: float,
    monthly_budget_usd: float,
    is_hard_breach: bool,
) -> dict[str, Any]:
    """Cost budget threshold alert (soft warning or hard-degrade notice)."""
    level = (
        "HARD LIMIT REACHED — Sonar degraded to neutral, CMC cache-only"
        if is_hard_breach
        else "Soft threshold warning"
    )
    emoji = "🛑" if is_hard_breach else "⚠️"
    blocks = [
        _header(f"{emoji} Cost budget: {level}"),
        _section(
            f"*Monthly spend:* ${month_spend_usd:,.2f} / ${monthly_budget_usd:,.2f} "
            f"({monthly_pct_used:.0%})\n*Daily budget used:* {daily_pct_used:.0%}\n"
            "Trading itself is never halted by cost guardrails; only qualitative/data"
            " enrichment degrades to protect budget."
        ),
    ]
    return {"blocks": blocks, "text": f"Cost budget: {level}"}


def kill_switch_state_change_blocks(active: bool, path: str) -> dict[str, Any]:
    """Kill-switch state change notification."""
    state = "ACTIVATED" if active else "CLEARED"
    emoji = "🛑" if active else "✅"
    blocks = [
        _header(f"{emoji} Kill switch {state}"),
        _section(
            f"Kill switch file: `{path}`\n"
            + (
                "All new entries are now blocked. Exits remain allowed."
                if active
                else "New entries are allowed again."
            )
        ),
    ]
    return {"blocks": blocks, "text": f"Kill switch {state}"}


def weekly_performance_blocks(
    week_str: str,
    total_trades: int,
    win_rate: float,
    profit_factor: float,
    expectancy_r: float,
    total_pnl_usd: float,
    sharpe_daily: float,
    api_cost_usd: float,
    net_pnl_after_costs_usd: float | None = None,
    intelligence_cost_per_trade_usd: float | None = None,
    budget_remaining_usd: float | None = None,
) -> dict[str, Any]:
    """Weekly performance report."""
    blocks = [
        _header(f"Weekly Performance — {week_str}"),
        _section(
            f"*Total trades:* {total_trades}\n"
            f"*Win rate:* {win_rate:.1%}\n"
            f"*Profit factor:* {profit_factor:.2f}\n"
            f"*Expectancy:* {expectancy_r:.2f}R\n"
            f"*Total PnL:* ${total_pnl_usd:,.2f}\n"
            f"*Sharpe (daily):* {sharpe_daily:.2f}"
        ),
        _divider(),
    ]
    cost_lines = [f"*API cost this week:* ${api_cost_usd:,.2f}"]
    if intelligence_cost_per_trade_usd is not None:
        cost_lines.append(
            f"*Intelligence cost per closed trade:* ${intelligence_cost_per_trade_usd:,.4f}"
        )
    if net_pnl_after_costs_usd is not None:
        cost_lines.append(f"*Net PnL after all costs:* ${net_pnl_after_costs_usd:,.2f}")
    if budget_remaining_usd is not None:
        cost_lines.append(f"*Monthly budget remaining:* ${budget_remaining_usd:,.2f}")
    blocks.append(_section("*Costs:*\n" + "\n".join(cost_lines)))
    return {"blocks": blocks, "text": f"Weekly Performance — {week_str}"}
