"""Envio de ordem com registro, e a ordem de teste."""

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from . import store
from .bridge_client import BridgeClient, OrderError

log = logging.getLogger(__name__)

# Stop de proteção da ordem de teste, em pontos (WIN: R$ 0,20/ponto; WDO: R$ 10/ponto)
TEST_STOP = {"WIN": 500, "WDO": 15}


def place(
    conn,
    bridge: BridgeClient,
    strategy: str,
    root: str,
    side: str,
    sl: float,
    tp: float = 0,
    volume=1,
    trail: float = 0,
) -> dict:
    order_id = uuid.uuid4().hex[:12]
    store.record_order(conn, order_id, strategy, root, side, volume, sl, tp, trail)
    try:
        pos = bridge.order(order_id, root, side, volume, sl, tp)
    except OrderError as e:
        store.finish_order(conn, order_id, "incerta" if e.uncertain else "recusada", message=str(e))
        raise
    store.finish_order(conn, order_id, "executada", pos)
    return pos


def sync_deals(conn, bridge: BridgeClient, lookback: timedelta = timedelta(days=7)) -> list[dict]:
    now = datetime.now(UTC)
    # +1 dia: tolera diferença de relógio entre as VPS e o servidor
    deals = bridge.deals(now - lookback, now + timedelta(days=1))
    store.upsert_deals(conn, deals)
    return deals


def _brl(v: float) -> str:
    return f"R$ {v:.2f}".replace(".", ",")


def run_test_trade(conn, bridge: BridgeClient, root: str, side: str, seconds: float, say=print) -> bool:
    """Abre 1 minicontrato na demo, espera e fecha. Devolve True se tudo funcionou."""
    try:
        h = bridge.health()
        if h.get("trade_mode") != 0:
            say("PARADO: a conta conectada não é demo. Nenhuma ordem enviada.")
            return False
        say(f"Conta demo {h.get('login')} em {h.get('server')}, saldo {_brl(h.get('balance') or 0)}")
        say(f"1/3 Enviando {'COMPRA' if side == 'buy' else 'VENDA'} de 1 {root}...")
        pos = place(conn, bridge, "teste", root, side, TEST_STOP[root])
    except OrderError as e:
        say(f"NÃO DEU: {e}")
        if e.uncertain:
            say("A ordem pode ter sido executada. Rode: trader fechar")
        return False
    say(f"    Executada: {pos['symbol']} a {pos['price_open']:g}, stop em {pos['sl']:g}")
    say(f"2/3 Esperando {seconds:g} segundos (Ctrl+C fecha antes)...")
    try:
        time.sleep(seconds)
    except KeyboardInterrupt:
        say("    Interrompido; fechando agora.")
    say("3/3 Fechando...")
    try:
        bridge.close(root)
    except OrderError as e:
        say(f"ATENÇÃO, não confirmei o fechamento: {e}")
        say("Rode: trader fechar   (a posição tem stop de proteção na corretora)")
        return False
    result = None
    for _ in range(10):  # o negócio de saída pode demorar um pouco no histórico
        try:
            deals = [d for d in sync_deals(conn, bridge) if d["position_id"] == pos["ticket"]]
        except OrderError:
            deals = []
        if any(d["entry"] == "out" for d in deals):
            result = sum(d["profit"] + d["costs"] for d in deals)
            break
        time.sleep(1)
    if result is None:
        say("FUNCIONOU: posição fechada. O resultado ainda não apareceu no histórico do MetaTrader.")
    else:
        say(f"FUNCIONOU: posição fechada. Resultado: {_brl(result)}")
    return True
