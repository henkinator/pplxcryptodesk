"""Daily trading universe construction.

Universe = CoinMarketCap top-N by market cap, plus the configured watchlist,
minus the blocklist, intersected with symbols actually tradable (i.e. having
a `<SYMBOL>/<QUOTE>` market) on at least one enabled, reachable venue.
"""

from __future__ import annotations

from dataclasses import dataclass

from desk.config import AppConfig, Settings
from desk.data.coinmarketcap import CoinMarketCapClient
from desk.data.exchanges import ExchangeGateway
from desk.logging_setup import get_logger

logger = get_logger("data.universe")


@dataclass(frozen=True)
class UniverseEntry:
    """A single symbol admitted into today's trading universe."""

    symbol: str
    market_cap_usd: float
    cmc_rank: int
    venues: tuple[str, ...]


def _tradable_symbols(gateway: ExchangeGateway, quote_currency: str) -> set[str]:
    """Return base symbols tradable against ``quote_currency`` on this venue."""
    try:
        markets: dict[str, dict] = gateway.client.load_markets()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "load_markets_failed",
            extra={"extra_fields": {"exchange": gateway.exchange_id, "error": str(exc)}},
        )
        return set()
    symbols: set[str] = set()
    for _market_symbol, market in markets.items():
        quote = market.get("quote")
        base = market.get("base")
        if quote == quote_currency and base:
            symbols.add(base.upper())
    return symbols


def build_universe(
    config: AppConfig,
    settings: Settings,
    cmc_client: CoinMarketCapClient,
    gateways: dict[str, ExchangeGateway],
) -> list[UniverseEntry]:
    """Build today's universe from CMC listings + watchlist, filtered by
    tradability on the enabled venues.

    Degrades gracefully: if CMC is unreachable, falls back to using just the
    watchlist (still intersected with tradable symbols, if any venues are
    reachable; otherwise returns the raw watchlist so downstream code has
    something to work with offline).
    """
    listings = cmc_client.listings_latest(limit=config.universe.top_n)
    watchlist = {s.upper() for s in config.universe.watchlist}
    blocklist = {s.upper() for s in config.universe.blocklist}

    candidates: dict[str, tuple[float, int]] = {}
    for listing in listings:
        sym = listing.symbol.upper()
        candidates[sym] = (listing.market_cap_usd, listing.cmc_rank)
    for sym in watchlist:
        candidates.setdefault(sym, (0.0, 0))

    candidates = {sym: v for sym, v in candidates.items() if sym not in blocklist}

    tradable_by_venue: dict[str, set[str]] = {}
    for exchange_id, gateway in gateways.items():
        tradable_by_venue[exchange_id] = _tradable_symbols(gateway, config.universe.quote_currency)

    all_tradable: set[str] = set()
    for symbols in tradable_by_venue.values():
        all_tradable |= symbols

    entries: list[UniverseEntry] = []
    for sym, (mcap, rank) in candidates.items():
        if all_tradable and sym not in all_tradable:
            continue
        venues = tuple(
            exchange_id for exchange_id, symbols in tradable_by_venue.items() if sym in symbols
        )
        if all_tradable and not venues:
            continue
        entries.append(UniverseEntry(symbol=sym, market_cap_usd=mcap, cmc_rank=rank, venues=venues))

    entries.sort(key=lambda e: (e.cmc_rank == 0, e.cmc_rank))

    if not entries:
        logger.warning(
            "universe_empty_fallback_to_watchlist",
            extra={"extra_fields": {"watchlist": sorted(watchlist)}},
        )
        entries = [
            UniverseEntry(symbol=sym, market_cap_usd=0.0, cmc_rank=0, venues=())
            for sym in sorted(watchlist - blocklist)
        ]
    return entries
