from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from typer.testing import CliRunner

from desk.cli import app
from desk.signals.qualitative import QualitativeSignal
from desk.signals.technical import Direction, TechnicalSignal


class FakeGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int) -> pd.DataFrame:
        self.calls.append((symbol, timeframe, limit))
        return pd.DataFrame()


def test_analyze_uses_base_symbol_for_sonar(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    gateway = FakeGateway()
    sonar_symbols: list[str] = []

    def fake_build_context() -> SimpleNamespace:
        return SimpleNamespace(
            settings=SimpleNamespace(
                perplexity_api_key="test-key",
                perplexity_model="sonar",
                desk_cache_dir="/tmp/cache",
            ),
            config=SimpleNamespace(
                universe=SimpleNamespace(quote_currency="USDT"),
                venues=SimpleNamespace(ohlcv_timeframe="1h", ohlcv_limit=100, enabled=["fake"]),
                indicators=SimpleNamespace(),
                technical_weights=SimpleNamespace(),
                qualitative=SimpleNamespace(
                    timeout_seconds=30,
                    max_retries=1,
                    neutral_score=5.0,
                    cost_per_request_usd=0.0,
                    cache_ttl_seconds=3600,
                ),
                aggregate=SimpleNamespace(
                    qualitative_weight=0.0,
                    veto_confidence_at_or_below=0.0,
                    veto_regulatory_risk_levels=set(),
                    veto_wash_trading_levels=set(),
                    act_threshold=7.0,
                    watch_threshold=4.0,
                ),
            ),
            cost_meter=SimpleNamespace(),
        )

    def fake_compute_technical_signal(
        symbol: str, ohlcv: pd.DataFrame, *_args: object
    ) -> TechnicalSignal:
        return TechnicalSignal(symbol=symbol, direction=Direction.BUY, score=7.0, reasons=["ok"])

    class FakeSonarClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def get_signal(self, symbol: str) -> QualitativeSignal:
            sonar_symbols.append(symbol)
            return QualitativeSignal(symbol=symbol, confidence_1_10=7.0, summary="ok")

    monkeypatch.setattr("desk.cli._build_context", fake_build_context)
    monkeypatch.setattr("desk.cli.build_gateways", lambda *_args, **_kwargs: {"fake": gateway})
    monkeypatch.setattr("desk.cli.compute_technical_signal", fake_compute_technical_signal)
    monkeypatch.setattr("desk.cli.SonarClient", FakeSonarClient)

    result = runner.invoke(app, ["analyze", "btc"])

    assert result.exit_code == 0
    assert gateway.calls == [("BTC/USDT", "1h", 100)]
    assert sonar_symbols == ["BTC"]
