"""Linha de comando do coletor.

collector-market migrate
collector-market backfill [--source binance] [--symbol BTCUSDT] [--timeframe M1] [--start 2025-01-01] [--end ...]
collector-market run          # migra, completa o histórico e segue sincronizando a cada poll_seconds
collector-market macro [--once]  # agenda econômica, Selic, PTAX, IPCA x Focus (painel de decisão)
"""

import argparse
import logging
import signal
import time
from datetime import UTC, datetime, timedelta

from trbot_core import db
from trbot_core.bus import Bus
from trbot_core.logging import log_fields, setup_logging
from trbot_core.models import Timeframe
from trbot_core.settings import get_settings

from .config import CollectorConfig, Instrument, load_config
from .pipeline import backfill_start, sync
from .sources.base import Source

log = logging.getLogger("collector_market")


def build_sources(settings) -> dict[str, Source]:
    from .sources.binance import BinanceSource
    from .sources.mt5_bridge import Mt5BridgeSource
    from .sources.yahoo import YahooSource

    sources: dict[str, Source] = {
        "binance": BinanceSource(settings.binance_base_url),
        "yahoo": YahooSource(),
    }
    if settings.mt5_bridge_url:
        sources["mt5"] = Mt5BridgeSource(settings.mt5_bridge_url, settings.mt5_bridge_token)
    return sources


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _selected(cfg: CollectorConfig, args) -> list[tuple[Instrument, Timeframe]]:
    out = []
    for inst in cfg.instruments:
        if args.source and inst.source != args.source:
            continue
        if args.symbol and inst.symbol != args.symbol:
            continue
        for tf in inst.timeframes:
            if args.timeframe and str(tf) != args.timeframe:
                continue
            out.append((inst, tf))
    return out


def recent_only(bus: Bus, max_age: timedelta = timedelta(minutes=10)):
    """Publica no Redis só candles recentes: o backfill grava no banco, mas não
    inunda o canal de tempo real com histórico."""

    def publish(candles):
        cutoff = datetime.now(UTC) - max_age
        bus.publish_candles([c for c in candles if c.ts >= cutoff])

    return publish


def sync_all(conn, sources, pairs, *, start=None, end=None, bus: Bus | None = None) -> None:
    for inst, tf in pairs:
        src = sources.get(inst.source)
        if src is None:
            log.info("fonte desligada; pulando", extra=log_fields(source=inst.source, symbol=inst.symbol))
            continue
        try:
            sync(
                conn,
                src,
                inst.symbol,
                tf,
                start or backfill_start(inst.backfill_days),
                end,
                resume=start is None,
                on_new=recent_only(bus) if bus else None,
            )
        except Exception:
            conn.rollback()
            fields = log_fields(source=inst.source, symbol=inst.symbol, timeframe=str(tf))
            log.exception("falha ao sincronizar", extra=fields)


def _stop_flag():
    state = {"stop": False}

    def _stop(*_):
        state["stop"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    return lambda: state["stop"]


def run_macro(conn, settings, *, once: bool = False) -> None:
    from .macro.runner import MacroCollector, loop, run_due

    collector = MacroCollector(conn, settings.calendar_file)
    if once:
        run_due(collector.jobs(), conn)
        return
    loop(collector, _stop_flag())
    log.info("coletor macro encerrado")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="collector-market")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    macro = sub.add_parser("macro")
    macro.add_argument("--once", action="store_true", help="coleta tudo uma vez e sai")
    for name in ("backfill", "run"):
        p = sub.add_parser(name)
        p.add_argument("--source")
        p.add_argument("--symbol")
        p.add_argument("--timeframe")
        if name == "backfill":
            p.add_argument("--start", help="ISO, ex. 2025-01-01; sem ele, continua de onde parou")
            p.add_argument("--end")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_level)
    conn = db.connect(settings.db_dsn)
    applied = db.apply_migrations(conn)
    if applied:
        log.info("migrações aplicadas", extra=log_fields(migrations=applied))
    if args.cmd == "migrate":
        return
    if args.cmd == "macro":
        run_macro(conn, settings, once=args.once)
        return

    cfg = load_config(settings.instruments_file)
    sources = build_sources(settings)
    pairs = _selected(cfg, args)

    if args.cmd == "backfill":
        sync_all(conn, sources, pairs, start=_parse_dt(args.start), end=_parse_dt(args.end))
        return

    bus = Bus.from_url(settings.redis_url)
    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    while not stop:
        t0 = time.monotonic()
        sync_all(conn, sources, pairs, bus=bus)
        wait = max(1.0, cfg.poll_seconds - (time.monotonic() - t0))
        while wait > 0 and not stop:
            time.sleep(min(wait, 1.0))
            wait -= 1.0
    log.info("coletor encerrado")


if __name__ == "__main__":
    main()
