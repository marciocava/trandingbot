"""Acesso ao PostgreSQL/TimescaleDB com SQL simples (psycopg 3)."""

import logging
from collections.abc import Iterable, Sequence
from datetime import datetime
from importlib import resources

import psycopg

from .models import Candle, Timeframe

log = logging.getLogger(__name__)

MIGRATION_LOCK = 7261221

UPSERT_SQL = """
INSERT INTO candles (ts, source, symbol, timeframe, open, high, low, close, volume, tick_volume)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (source, symbol, timeframe, ts) DO UPDATE SET
  open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
  close = EXCLUDED.close, volume = EXCLUDED.volume, tick_volume = EXCLUDED.tick_volume
"""


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=False)


def apply_migrations(conn: psycopg.Connection) -> list[str]:
    """Aplica, em ordem, os arquivos migrations/*.sql ainda não aplicados."""
    # Vários serviços sobem juntos e chamam isto: um de cada vez.
    conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK,))
    conn.commit()
    try:
        return _apply_migrations(conn)
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK,))
        conn.commit()


def _apply_migrations(conn: psycopg.Connection) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    conn.commit()
    applied = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
    files = sorted(
        (f for f in resources.files("trbot_core.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    done = []
    for f in files:
        if f.name in applied:
            continue
        log.info("aplicando migração %s", f.name)
        with conn.transaction():
            conn.execute(f.read_text())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
        done.append(f.name)
    # Com autocommit desligado, transaction() vira savepoint da transação aberta:
    # sem este commit, um "collector-market migrate" isolado desfazia tudo ao sair.
    conn.commit()
    return done


def upsert_candles(conn: psycopg.Connection, candles: Iterable[Candle]) -> int:
    rows = [
        (c.ts, c.source, c.symbol, str(c.timeframe), c.open, c.high, c.low, c.close, c.volume, c.tick_volume)
        for c in candles
    ]
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(UPSERT_SQL, rows)
    conn.commit()
    return len(rows)


def latest_ts(conn: psycopg.Connection, source: str, symbol: str, timeframe: Timeframe) -> datetime | None:
    row = conn.execute(
        "SELECT max(ts) FROM candles WHERE source = %s AND symbol = %s AND timeframe = %s",
        (source, symbol, str(timeframe)),
    ).fetchone()
    conn.commit()
    return row[0] if row else None


def fetch_candles(
    conn: psycopg.Connection,
    source: str,
    symbol: str,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
) -> Sequence[Candle]:
    rows = conn.execute(
        "SELECT ts, open, high, low, close, volume, tick_volume FROM candles"
        " WHERE source = %s AND symbol = %s AND timeframe = %s AND ts >= %s AND ts < %s ORDER BY ts",
        (source, symbol, str(timeframe), start, end),
    ).fetchall()
    conn.commit()
    return [Candle(source, symbol, timeframe, r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows]
