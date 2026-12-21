"""Linha de comando do trader (só conta demo; a trava final fica na ponte).

trader teste [--ativo WIN|WDO] [--venda] [--segundos 30]   abre 1 minicontrato e fecha
trader posicoes                                            posições abertas do robô
trader fechar [--ativo WIN|WDO]                            fecha as posições do robô
trader run                                                 grava os negócios do robô no banco
"""

import argparse
import logging
import signal
import sys
import threading

from trbot_core import db
from trbot_core.logging import setup_logging
from trbot_core.settings import get_settings

from .bridge_client import BridgeClient, OrderError
from .orders import run_test_trade, sync_deals

log = logging.getLogger("trader")


def run(settings, bridge: BridgeClient | None, stop: threading.Event, every: float = 30) -> None:
    conn = db.connect(settings.db_dsn)
    db.apply_migrations(conn)
    if bridge is None:
        log.warning("MT5_BRIDGE_URL vazio: trader ocioso")
        stop.wait()
        return
    log.info("trader no ar: registrando negócios da conta demo; ordens só por comando")
    last_error = None
    while not stop.is_set():
        try:
            sync_deals(conn, bridge)
            last_error = None
        except OrderError as e:
            if str(e) != last_error:  # não repete a mesma falha a cada 30 s
                log.warning("não li os negócios: %s", e)
            last_error = str(e)
        stop.wait(every)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="trader")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("posicoes")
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
