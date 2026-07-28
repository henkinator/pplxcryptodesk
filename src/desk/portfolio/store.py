"""SQLite (WAL mode) persistence layer: positions, orders, signals, equity,
api_costs, and runs. Migrations are idempotent (``CREATE TABLE IF NOT
EXISTS``), so `Store` can be constructed against a fresh or existing file
safely and repeatedly.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from desk.execution.base import Order, OrderSide, OrderStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    trade_mode TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity REAL NOT NULL,
    price REAL NOT NULL,
    status TEXT NOT NULL,
    venue TEXT NOT NULL,
    fee_usd REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    filled_at TEXT
);

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity REAL NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss_price REAL NOT NULL,
    take_profit_price REAL NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    exit_price REAL,
    pnl_usd REAL,
    r_multiple REAL,
    status TEXT NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    technical_score REAL NOT NULL,
    qualitative_score REAL NOT NULL,
    final_score REAL NOT NULL,
    action TEXT NOT NULL,
    direction TEXT NOT NULL,
    reasons TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS equity_curve (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    equity_usd REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS api_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    symbol TEXT,
    cost_usd REAL NOT NULL,
    created_at TEXT NOT NULL,
    service TEXT NOT NULL DEFAULT '',
    operation TEXT NOT NULL DEFAULT '',
    units_json TEXT NOT NULL DEFAULT '{}',
    unit_cost_usd REAL NOT NULL DEFAULT 0,
    run_id INTEGER,
    cache_hit INTEGER NOT NULL DEFAULT 0
);
"""

_MIGRATIONS_ADDITIVE = [
    "ALTER TABLE api_costs ADD COLUMN service TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE api_costs ADD COLUMN operation TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE api_costs ADD COLUMN units_json TEXT NOT NULL DEFAULT '{}'",
    "ALTER TABLE api_costs ADD COLUMN unit_cost_usd REAL NOT NULL DEFAULT 0",
    "ALTER TABLE api_costs ADD COLUMN run_id INTEGER",
    "ALTER TABLE api_costs ADD COLUMN cache_hit INTEGER NOT NULL DEFAULT 0",
]


@dataclass(frozen=True)
class Position:
    """A row from the ``positions`` table."""

    id: int
    symbol: str
    side: str
    quantity: float
    entry_price: float
    stop_loss_price: float
    take_profit_price: float
    opened_at: datetime
    closed_at: datetime | None
    exit_price: float | None
    pnl_usd: float | None
    r_multiple: float | None
    status: str


@dataclass
class Store:
    """SQLite-backed data access object for all persistent app state."""

    db_path: str | Path = "data/desk.sqlite3"

    def __post_init__(self) -> None:
        path = Path(self.db_path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._migrate()

    def _migrate(self) -> None:
        with self._cursor() as cur:
            cur.executescript(_SCHEMA)
        for statement in _MIGRATIONS_ADDITIVE:
            try:
                with self._cursor() as cur:
                    cur.execute(statement)
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise

    @contextmanager
    def _cursor(self) -> Iterator[sqlite3.Cursor]:
        cur = self._conn.cursor()
        try:
            yield cur
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        finally:
            cur.close()

    def close(self) -> None:
        self._conn.close()

    # --- runs -----------------------------------------------------------
    def record_run(self, trade_mode: str, note: str = "") -> int:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO runs (started_at, trade_mode, note) VALUES (?, ?, ?)",
                (datetime.now(UTC).isoformat(), trade_mode, note),
            )
            # lastrowid is Optional[int] in the stubs; it is always set after an
            # INSERT on a rowid table, but assert rather than blind-cast.
            row_id = cur.lastrowid
            if row_id is None:  # pragma: no cover - defensive
                raise RuntimeError("INSERT did not produce a rowid")
            return int(row_id)

    # --- orders -----------------------------------------------------------
    def record_order(self, order: Order) -> None:
        with self._cursor() as cur:
            cur.execute(
                """INSERT OR REPLACE INTO orders
                   (id, symbol, side, quantity, price, status, venue, fee_usd,
                    created_at, filled_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    order.id,
                    order.symbol,
                    order.side.value,
                    order.quantity,
                    order.price,
                    order.status.value,
                    order.venue,
                    order.fee_usd,
                    order.created_at.isoformat(),
                    order.filled_at.isoformat() if order.filled_at else None,
                ),
            )

    def list_orders(self, symbol: str | None = None) -> list[Order]:
        with self._cursor() as cur:
            if symbol:
                cur.execute("SELECT * FROM orders WHERE symbol = ? ORDER BY created_at", (symbol,))
            else:
                cur.execute("SELECT * FROM orders ORDER BY created_at")
            rows = cur.fetchall()
        return [
            Order(
                id=row["id"],
                symbol=row["symbol"],
                side=OrderSide(row["side"]),
                quantity=row["quantity"],
                price=row["price"],
                status=OrderStatus(row["status"]),
                venue=row["venue"],
                fee_usd=row["fee_usd"],
                created_at=datetime.fromisoformat(row["created_at"]),
                filled_at=datetime.fromisoformat(row["filled_at"]) if row["filled_at"] else None,
            )
            for row in rows
        ]

    # --- positions ---------------------------------------------------------
    def open_position(
        self,
        symbol: str,
        side: str,
        quantity: float,
        entry_price: float,
        stop_loss_price: float,
        take_profit_price: float,
    ) -> int:
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO positions
                   (symbol, side, quantity, entry_price, stop_loss_price, take_profit_price,
                    opened_at, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'open')""",
                (
                    symbol,
                    side,
                    quantity,
                    entry_price,
                    stop_loss_price,
                    take_profit_price,
                    datetime.now(UTC).isoformat(),
                ),
            )
            # lastrowid is Optional[int] in the stubs; it is always set after an
            # INSERT on a rowid table, but assert rather than blind-cast.
            row_id = cur.lastrowid
            if row_id is None:  # pragma: no cover - defensive
                raise RuntimeError("INSERT did not produce a rowid")
            return int(row_id)

    def close_position(self, position_id: int, exit_price: float) -> None:
        with self._cursor() as cur:
            cur.execute(
                "SELECT quantity, entry_price, stop_loss_price, side FROM positions WHERE id = ?",
                (position_id,),
            )
            row = cur.fetchone()
            if row is None:
                return
            quantity, entry_price, stop_loss_price, side = (
                row["quantity"],
                row["entry_price"],
                row["stop_loss_price"],
                row["side"],
            )
            direction = 1 if side == "buy" else -1
            pnl_usd = (exit_price - entry_price) * quantity * direction
            risk_per_unit = abs(entry_price - stop_loss_price) or 1e-9
            r_multiple = ((exit_price - entry_price) * direction) / risk_per_unit
            cur.execute(
                """UPDATE positions
                   SET closed_at = ?, exit_price = ?, pnl_usd = ?, r_multiple = ?, status = 'closed'
                   WHERE id = ?""",
                (datetime.now(UTC).isoformat(), exit_price, pnl_usd, r_multiple, position_id),
            )

    def list_positions(self, status: str | None = None) -> list[Position]:
        with self._cursor() as cur:
            if status:
                cur.execute(
                    "SELECT * FROM positions WHERE status = ? ORDER BY opened_at", (status,)
                )
            else:
                cur.execute("SELECT * FROM positions ORDER BY opened_at")
            rows = cur.fetchall()
        return [
            Position(
                id=row["id"],
                symbol=row["symbol"],
                side=row["side"],
                quantity=row["quantity"],
                entry_price=row["entry_price"],
                stop_loss_price=row["stop_loss_price"],
                take_profit_price=row["take_profit_price"],
                opened_at=datetime.fromisoformat(row["opened_at"]),
                closed_at=datetime.fromisoformat(row["closed_at"]) if row["closed_at"] else None,
                exit_price=row["exit_price"],
                pnl_usd=row["pnl_usd"],
                r_multiple=row["r_multiple"],
                status=row["status"],
            )
            for row in rows
        ]

    # --- signals -----------------------------------------------------------
    def record_signal(
        self,
        symbol: str,
        technical_score: float,
        qualitative_score: float,
        final_score: float,
        action: str,
        direction: str,
        reasons: list[str],
    ) -> None:
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO signals
                   (symbol, technical_score, qualitative_score, final_score, action, direction,
                    reasons, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    symbol,
                    technical_score,
                    qualitative_score,
                    final_score,
                    action,
                    direction,
                    json.dumps(reasons),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def list_signals(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute("SELECT * FROM signals ORDER BY created_at DESC LIMIT ?", (limit,))
            rows = cur.fetchall()
        return [dict(row) for row in rows]

    # --- equity curve --------------------------------------------------
    def record_equity(self, equity_usd: float, timestamp: datetime | None = None) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO equity_curve (timestamp, equity_usd) VALUES (?, ?)",
                ((timestamp or datetime.now(UTC)).isoformat(), equity_usd),
            )

    def equity_curve(self) -> list[tuple[datetime, float]]:
        with self._cursor() as cur:
            cur.execute("SELECT timestamp, equity_usd FROM equity_curve ORDER BY timestamp")
            rows = cur.fetchall()
        return [(datetime.fromisoformat(row["timestamp"]), row["equity_usd"]) for row in rows]

    # --- api costs -----------------------------------------------------
    def record_api_cost(
        self,
        provider: str,
        cost_usd: float,
        symbol: str | None = None,
        service: str = "",
        operation: str = "",
        units: dict[str, Any] | None = None,
        unit_cost_usd: float = 0.0,
        run_id: int | None = None,
        cache_hit: bool = False,
    ) -> None:
        """Record a single billable (or cache-avoided, $0) event.

        Every Sonar call, CoinMarketCap call, and order placement should
        call this so the full cost ledger is queryable later. Cache hits
        must still be recorded (with cost_usd=0, cache_hit=True) so savings
        are visible.
        """
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO api_costs
                   (provider, symbol, cost_usd, created_at, service, operation, units_json,
                    unit_cost_usd, run_id, cache_hit)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    provider,
                    symbol,
                    cost_usd,
                    datetime.now(UTC).isoformat(),
                    service,
                    operation,
                    json.dumps(units or {}),
                    unit_cost_usd,
                    run_id,
                    1 if cache_hit else 0,
                ),
            )

    def total_api_cost(self, provider: str | None = None) -> float:
        with self._cursor() as cur:
            if provider:
                cur.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM api_costs WHERE provider = ?",
                    (provider,),
                )
            else:
                cur.execute("SELECT COALESCE(SUM(cost_usd), 0) AS total FROM api_costs")
            row = cur.fetchone()
        return float(row["total"]) if row else 0.0

    def list_api_costs(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return raw api_costs rows (as dicts) optionally filtered by a
        half-open [since, until) UTC datetime window."""
        query = "SELECT * FROM api_costs"
        clauses: list[str] = []
        params: list[Any] = []
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since.isoformat())
        if until is not None:
            clauses.append("created_at < ?")
            params.append(until.isoformat())
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at"
        with self._cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
        results = []
        for row in rows:
            item = dict(row)
            try:
                item["units"] = json.loads(item.get("units_json") or "{}")
            except json.JSONDecodeError:
                item["units"] = {}
            item["cache_hit"] = bool(item.get("cache_hit"))
            results.append(item)
        return results
