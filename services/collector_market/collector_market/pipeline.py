"""Backfill e sincronização incremental: busca na fonte, grava no banco, publica no Redis."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import islice

from trbot_core import db
from trbot_core.logging import log_fields
from trbot_core.models import Candle, Timeframe

from .sources.base import Source

log = logging.getLogger(__name__)
BATCH = 5000


def _batched(it, n):
    it = iter(it)
    while chunk := list(islice(it, n)):
        yield chunk


def sync(
    conn,
    source: Source,
    symbol: str,
    timeframe: Timeframe,
    start: datetime,
    end: datetime | None = None,
    *,
    resume: bool = True,
    on_new: Callable[[list[Candle]], None] | None = None,
    now: datetime | None = None,
) -> int:
    """Grava candles fechados de [start, end). Com resume, começa do último candle
    gravado (regravando-o, caso tenha sido salvo ainda incompleto). Idempotente."""
    now = now or datetime.now(UTC)
    end = min(end or now, now)

    if resume:
        last = db.latest_ts(conn, source.name, symbol, timeframe)
        if last and last > start:
            start = last

    lookback = source.max_lookback(timeframe)
    if lookback and start < now - lookback:
        log.warning(
            "fonte não tem histórico tão antigo; início ajustado",
            extra=log_fields(source=source.name, symbol=symbol, timeframe=str(timeframe), pedido=start.isoformat()),
        )
        start = now - lookback

    if start >= end:
        return 0

    fields = dict(source=source.name, symbol=symbol, timeframe=str(timeframe))
    long_run = end - start > timedelta(days=2)
    if long_run:
        log.info("carregando histórico", extra=log_fields(**fields, start=start.isoformat(), end=end.isoformat()))
    total = 0
    for chunk in _batched((c for c in source.fetch(symbol, timeframe, start, end) if c.is_closed(now)), BATCH):
        total += db.upsert_candles(conn, chunk)
        if on_new:
            on_new(chunk)
        if long_run:
            log.info("progresso", extra=log_fields(**fields, ate=chunk[-1].ts.isoformat(), candles=total))
    log.info(
        "sincronizado",
        extra=log_fields(
            source=source.name,
            symbol=symbol,
            timeframe=str(timeframe),
            start=start.isoformat(),
            end=end.isoformat(),
            candles=total,
        ),
    )
    return total


def backfill_start(backfill_days: int, now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return (now - timedelta(days=backfill_days)).replace(hour=0, minute=0, second=0, microsecond=0)
