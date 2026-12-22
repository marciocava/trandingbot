"""Registro de ordens e negócios no banco."""

from datetime import UTC, datetime

import psycopg


def record_order(conn: psycopg.Connection, order_id, strategy, root, side, volume, sl, tp, trail=0) -> None:
    """Gravado ANTES do envio, para nenhuma ordem existir sem registro."""
    conn.execute(
        "INSERT INTO bot_orders (id, strategy, root, side, volume, sl_points, tp_points, trail_points)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (order_id, strategy, root, side, volume, sl, tp, trail),
    )
    conn.commit()


def finish_order(conn: psycopg.Connection, order_id, status, position: dict | None = None, message=None) -> None:
    p = position or {}
    conn.execute(
        "UPDATE bot_orders SET status = %s, position_id = %s, symbol = %s, price = %s, message = %s WHERE id = %s",
        (status, p.get("ticket"), p.get("symbol"), p.get("price_open"), message, order_id),
    )
    conn.commit()


def record_decision(conn: psycopg.Connection, ts: datetime, strategy, root, verdict, accepted: bool, reason) -> None:
    conn.execute(
        "INSERT INTO bot_decisions (ts, strategy, root, side, accepted, reason, volume_ratio, macro)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (strategy, root, ts) DO UPDATE"
        " SET accepted = EXCLUDED.accepted, reason = EXCLUDED.reason",
        (ts, strategy, root, verdict.side, accepted, reason, verdict.volume_ratio, verdict.macro),
    )
    conn.commit()


def upsert_deals(conn: psycopg.Connection, deals: list[dict]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bot_deals (ticket, position_id, ts, symbol, side, entry, volume, price, profit, costs)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (ticket) DO UPDATE SET profit = EXCLUDED.profit, costs = EXCLUDED.costs",
            [
                (
                    d["ticket"],
                    d["position_id"],
                    datetime.fromtimestamp(d["time"], UTC),
                    d["symbol"],
                    d["side"],
                    d["entry"],
                    d["volume"],
                    d["price"],
                    d["profit"],
                    d["costs"],
                )
                for d in deals
            ],
        )
    conn.commit()
