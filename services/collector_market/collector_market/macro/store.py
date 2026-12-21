"""Gravação idempotente das tabelas macro (migração 002_macro.sql)."""

from collections.abc import Iterable

import psycopg

from .models import EconEvent, Expectation, MacroPoint

EVENTS_SQL = """
INSERT INTO econ_events (source, event_key, ts, country, title, impact, forecast, previous, actual, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
ON CONFLICT (source, event_key) DO UPDATE SET
  ts = EXCLUDED.ts, country = EXCLUDED.country, title = EXCLUDED.title, impact = EXCLUDED.impact,
  forecast = COALESCE(EXCLUDED.forecast, econ_events.forecast),
  previous = COALESCE(EXCLUDED.previous, econ_events.previous),
  actual = COALESCE(EXCLUDED.actual, econ_events.actual),
  updated_at = now()
"""

POINTS_SQL = """
INSERT INTO macro_series (series, ts, value, tag) VALUES (%s, %s, %s, %s)
ON CONFLICT (series, ts, tag) DO UPDATE SET value = EXCLUDED.value
"""

EXPECT_SQL = """
INSERT INTO macro_expectations (indicator, ref_month, survey_date, median, mean, respondents)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (indicator, ref_month, survey_date) DO UPDATE SET
  median = EXCLUDED.median, mean = EXCLUDED.mean, respondents = EXCLUDED.respondents
"""


def _run(conn: psycopg.Connection, sql: str, rows: list[tuple]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(sql, rows)
    conn.commit()
    return len(rows)


def upsert_events(conn: psycopg.Connection, events: Iterable[EconEvent]) -> int:
    # Deduplica pela chave: a mesma chave duas vezes no lote quebraria o ON CONFLICT
    by_key = {(e.source, e.event_key): e for e in events}
    rows = [
        (e.source, e.event_key, e.ts, e.country, e.title, e.impact, e.forecast or None, e.previous or None, e.actual)
        for e in by_key.values()
    ]
    return _run(conn, EVENTS_SQL, rows)


def upsert_points(conn: psycopg.Connection, points: Iterable[MacroPoint]) -> int:
    by_key = {(p.series, p.ts, p.tag): p for p in points}
    return _run(conn, POINTS_SQL, [(p.series, p.ts, p.value, p.tag) for p in by_key.values()])


def upsert_expectations(conn: psycopg.Connection, items: Iterable[Expectation]) -> int:
    by_key = {(x.indicator, x.ref_month, x.survey_date): x for x in items}
    rows = [(x.indicator, x.ref_month, x.survey_date, x.median, x.mean, x.respondents) for x in by_key.values()]
    return _run(conn, EXPECT_SQL, rows)
