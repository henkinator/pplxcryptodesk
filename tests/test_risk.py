"""Risk gate, position sizing, and kill-switch behaviour."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from desk.config import RiskConfig
from desk.risk import kill_switch
from desk.risk.engine import PortfolioState, RiskEngine

NOW = datetime(2026, 7, 27, 12, 0, tzinfo=UTC)
SYMBOL = "BTC/USD"


def _engine(cfg: RiskConfig, control_dir: str = "control") -> RiskEngine:
    return RiskEngine(config=cfg, trade_mode="paper", control_dir=control_dir, now_fn=lambda: NOW)


def _healthy_state(**overrides) -> PortfolioState:
    base = {
        "equity_usd": 10_000.0,
        "peak_equity_usd": 10_000.0,
        "starting_equity_today_usd": 10_000.0,
        "open_position_count": 0,
        "trades_today": 0,
        "last_entry_time_by_symbol": {},
        "last_data_timestamp_by_symbol": {SYMBOL: NOW - timedelta(minutes=1)},
    }
    base.update(overrides)
    return PortfolioState(**base)


# --- kill switch ---------------------------------------------------------


def test_kill_switch_inactive_when_file_absent(tmp_path) -> None:
    assert kill_switch.is_active(tmp_path) is False


def test_kill_switch_active_when_file_present(tmp_path) -> None:
    (tmp_path / "KILL_SWITCH").touch()
    assert kill_switch.is_active(tmp_path) is True


def test_kill_switch_path_is_not_created_by_reading(tmp_path) -> None:
    """Reading state must never create the file."""
    path = kill_switch.kill_switch_path(tmp_path)
    kill_switch.is_active(tmp_path)
    assert not path.exists()


def test_kill_switch_blocks_entries(tmp_path, risk_cfg) -> None:
    (tmp_path / "KILL_SWITCH").touch()
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, _healthy_state(), {SYMBOL})
    assert result.allowed is False
    assert any("Kill switch" in r for r in result.reasons)


def test_kill_switch_still_allows_exits(tmp_path, risk_cfg) -> None:
    (tmp_path / "KILL_SWITCH").touch()
    result = _engine(risk_cfg, str(tmp_path)).check_entry(
        SYMBOL, _healthy_state(), {SYMBOL}, is_exit=True
    )
    assert result.allowed is True


# --- gate rejections -----------------------------------------------------


def test_healthy_state_is_allowed(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, _healthy_state(), {SYMBOL})
    assert result.allowed is True, result.reasons


def test_daily_loss_cap_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(equity_usd=9_400.0)  # -6% vs 5% cap
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert result.allowed is False
    assert any("Daily loss cap" in r for r in result.reasons)


def test_max_drawdown_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(
        equity_usd=8_000.0, peak_equity_usd=10_000.0, starting_equity_today_usd=8_000.0
    )
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert result.allowed is False
    assert any("Max drawdown" in r for r in result.reasons)


def test_max_concurrent_positions_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(open_position_count=5)
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert any("Max concurrent positions" in r for r in result.reasons)


def test_max_trades_per_day_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(trades_today=10)
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert any("Max trades/day" in r for r in result.reasons)


def test_symbol_not_in_allowlist_blocks(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).check_entry("DOGE/USD", _healthy_state(), {SYMBOL})
    assert any("not in allowlist" in r for r in result.reasons)


def test_cooldown_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(last_entry_time_by_symbol={SYMBOL: NOW - timedelta(minutes=10)})
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert any("Cooldown active" in r for r in result.reasons)


def test_cooldown_expired_is_allowed(tmp_path, risk_cfg) -> None:
    state = _healthy_state(last_entry_time_by_symbol={SYMBOL: NOW - timedelta(minutes=120)})
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert result.allowed is True, result.reasons


def test_stale_data_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(last_data_timestamp_by_symbol={SYMBOL: NOW - timedelta(hours=5)})
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert any("stale" in r for r in result.reasons)


def test_missing_data_timestamp_blocks(tmp_path, risk_cfg) -> None:
    state = _healthy_state(last_data_timestamp_by_symbol={})
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert any("No market data timestamp" in r for r in result.reasons)


def test_multiple_breaches_report_all_reasons(tmp_path, risk_cfg) -> None:
    state = _healthy_state(open_position_count=9, trades_today=99)
    result = _engine(risk_cfg, str(tmp_path)).check_entry(SYMBOL, state, {SYMBOL})
    assert len(result.reasons) >= 2


# --- position sizing -----------------------------------------------------


def test_position_size_risk_matches_configured_fraction(tmp_path, risk_cfg) -> None:
    """risk = equity * fraction; qty = risk / (ATR * stop multiple)."""
    cfg = replace(risk_cfg, max_position_notional_usd=100_000.0)
    engine = _engine(cfg, str(tmp_path))
    result = engine.position_size(
        equity_usd=10_000.0, entry_price=100.0, atr_value=2.0, risk_fraction=0.01
    )
    # stop distance = 2.0 * 1.5 = 3.0; risk = 100 USD; qty = 33.333...
    assert result.risk_usd == pytest.approx(100.0)
    assert result.quantity == pytest.approx(100.0 / 3.0, rel=1e-6)


def test_notional_cap_binds_before_risk_sizing(tmp_path, risk_cfg) -> None:
    """The 2000 USD default notional cap limits qty to 20 at a 100 USD price."""
    result = _engine(risk_cfg, str(tmp_path)).position_size(10_000.0, 100.0, 2.0, 0.01)
    assert result.quantity == pytest.approx(20.0)


def test_stop_loss_is_atr_multiple_below_entry(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).position_size(10_000.0, 100.0, 2.0, 0.01)
    assert result.stop_loss_price == pytest.approx(97.0)


def test_take_profit_is_two_r(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).position_size(10_000.0, 100.0, 2.0, 0.01)
    assert result.take_profit_price == pytest.approx(106.0)


def test_risk_fraction_is_clamped_to_configured_band(tmp_path, risk_cfg) -> None:
    engine = _engine(risk_cfg, str(tmp_path))
    huge = engine.position_size(10_000.0, 100.0, 2.0, risk_fraction=0.99)
    assert huge.risk_usd == pytest.approx(10_000.0 * risk_cfg.risk_per_trade_pct_max)


def test_position_notional_is_capped(tmp_path, risk_cfg) -> None:
    cfg = replace(risk_cfg, max_position_notional_usd=500.0)
    result = _engine(cfg, str(tmp_path)).position_size(1_000_000.0, 100.0, 2.0, 0.02)
    assert result.notional_usd <= 500.0 + 1e-6


def test_below_min_notional_returns_zero_quantity(tmp_path, risk_cfg) -> None:
    cfg = replace(risk_cfg, min_notional_usd=1_000_000.0)
    result = _engine(cfg, str(tmp_path)).position_size(100.0, 100.0, 2.0, 0.01)
    assert result.quantity == 0.0


def test_zero_atr_falls_back_to_percentage_stop(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).position_size(10_000.0, 100.0, 0.0, 0.01)
    assert result.quantity > 0
    assert result.stop_loss_price == pytest.approx(99.0)


def test_zero_entry_price_returns_empty_result(tmp_path, risk_cfg) -> None:
    result = _engine(risk_cfg, str(tmp_path)).position_size(10_000.0, 0.0, 2.0, 0.01)
    assert result.quantity == 0.0
