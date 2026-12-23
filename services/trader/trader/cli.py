"""Linha de comando do trader (só conta demo; a trava final fica na ponte).

trader teste [--ativo WIN|WDO] [--venda] [--segundos 30]   abre 1 minicontrato e fecha
trader posicoes                                            posições abertas do robô
trader fechar [--ativo WIN|WDO]                            fecha as posições do robô
trader backtest                                            testa as estratégias no histórico
trader pesquisa                                            reescolhe as variações (alguns minutos) e testa
trader pausar / trader retomar                             para ou libera novas ordens automáticas
trader run                                                 robô automático (TRADER_AUTO) e registro dos negócios
"""

import argparse
import logging
import signal
import sys
import threading
from datetime import UTC, datetime

import psycopg

from trbot_core import db
from trbot_core.logging import setup_logging
from trbot_core.settings import get_settings

from . import backtest, market
from .bridge_client import BridgeClient, OrderError
from .engine import Engine, set_paused
from .orders import run_test_trade, sync_deals

log = logging.getLogger("trader")


def run(settings, bridge: BridgeClient | None, stop: threading.Event, every: float = 10) -> None:
    conn = db.connect(settings.db_dsn)
    db.apply_migrations(conn)
    if bridge is None:
        log.warning("MT5_BRIDGE_URL vazio: trader ocioso")
        stop.wait()
        return
    engine = Engine(conn, bridge, settings.trader_auto, settings.trader_daily_loss, settings.trader_regras_m5)
    log.info(
        "trader no ar, só conta demo: modo=%s, perda máxima do dia=R$ %.2f, regras do M5 (tendência e stop móvel)=%s",
        engine.mode,
        engine.limit,
        "ligadas" if engine.m5_rules else "desligadas",
    )
    last_error = backtest_day = None
    while not stop.is_set():
        local = datetime.now(UTC).astimezone(market.BRT)
        # Refaz o backtest ao subir e uma vez por dia, antes da abertura.
        if backtest_day is None or (backtest_day != local.date() and local.hour >= 7):
            backtest_day = local.date()
            try:
                backtest.run_all(conn)
            except psycopg.Error:
                conn.rollback()
                log.exception("backtest falhou")
        try:
            sync_deals(conn, bridge)  # antes do robô: o limite de perda usa estes negócios
            engine.step()
            last_error = None
        except OrderError as e:
            if str(e) != last_error:  # não repete a mesma falha a cada volta
                log.warning("ponte: %s", e)
            last_error = str(e)
        stop.wait(every)


def print_backtest(rows: list[dict]) -> None:
    for r in rows:
        name = f"{r['strategy']} {r['root']}"
        if not r["trades"]:
            print(f"{name:24} sem operações no histórico")
            continue
        proof = f"prova R$ {r['recent_result']:.2f} em {r['recent_trades']}" if r["recent_trades"] else "sem prova"
        print(
            f"{name:24} {r['status'].upper():20} total R$ {r['result']:.2f} em {r['trades']} operações,"
            f" {100 * r['wins'] / r['trades']:.0f}% de acerto, pior queda R$ {r['max_drawdown']:.2f}, {proof}"
        )
    print(f"Prova: de {backtest.HOLDOUT:%d/%m/%Y} em diante, período que não participou da escolha.")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="trader")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    for name in ("posicoes", "backtest", "pesquisa", "pausar", "retomar"):
        sub.add_parser(name)
    test = sub.add_parser("teste")
    test.add_argument("--venda", action="store_true")
    test.add_argument("--segundos", type=float, default=30)
    close = sub.add_parser("fechar")
    test.add_argument("--ativo", type=str.upper, choices=["WIN", "WDO"], default="WIN")
    close.add_argument("--ativo", type=str.upper, choices=["WIN", "WDO"])
    args = parser.parse_args(argv)

    settings = get_settings()
    bridge = None
    if settings.mt5_bridge_url:
        bridge = BridgeClient(settings.mt5_bridge_url, settings.mt5_bridge_token)

    if args.cmd == "run":
        setup_logging(settings.log_level)
        stop = threading.Event()
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: stop.set())
        run(settings, bridge, stop)
        return

    if args.cmd in ("backtest", "pesquisa", "pausar", "retomar"):
        conn = db.connect(settings.db_dsn)
        db.apply_migrations(conn)
        if args.cmd in ("backtest", "pesquisa"):
            print("Calculando, pode levar alguns minutos...", flush=True)
            print_backtest(backtest.run_all(conn, research=args.cmd == "pesquisa"))
        else:
            set_paused(conn, args.cmd == "pausar")
            print("Robô pausado: nenhuma ordem nova." if args.cmd == "pausar" else "Robô liberado.")
            print("Posições abertas continuam com stop. Para fechar: trader fechar" if args.cmd == "pausar" else "")
        return

    if bridge is None:
        sys.exit("MT5_BRIDGE_URL não está configurado no Coolify.")
    try:
        if args.cmd == "teste":
            conn = db.connect(settings.db_dsn)
            db.apply_migrations(conn)
            ok = run_test_trade(conn, bridge, args.ativo, "sell" if args.venda else "buy", args.segundos)
            sys.exit(0 if ok else 1)
        if args.cmd == "posicoes":
            found = bridge.positions()
            for p in found:
                side = "comprado" if p["side"] == "buy" else "vendido"
                print(f"{p['symbol']}: {side} {p['volume']:g} a {p['price_open']:g}, resultado R$ {p['profit']:.2f}")
            if not found:
                print("Nenhuma posição aberta pelo robô.")
        elif args.cmd == "fechar":
            print(f"Posições fechadas: {len(bridge.close(args.ativo))}")
    except OrderError as e:
        sys.exit(f"NÃO DEU: {e}")


if __name__ == "__main__":
    main()
