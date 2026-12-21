"""Laço do coletor macro: cada fonte no seu ritmo, uma falha não derruba as outras."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from trbot_core.logging import log_fields

from . import fixed, store
from .bcb import BcbSource
from .forexfactory import ForexFactorySource
from .ibge import IbgeSource

log = logging.getLogger("collector_macro")


@dataclass
class Job:
    name: str
    every: timedelta
    run: Callable[[bool], int]  # recebe "primeira vez?" e devolve quantas linhas gravou
    last: datetime | None = None
    done_once: bool = False


@dataclass
class MacroCollector:
    conn: object
    calendar_file: str
    ff: ForexFactorySource = field(default_factory=ForexFactorySource)
    bcb: BcbSource = field(default_factory=BcbSource)
    ibge: IbgeSource = field(default_factory=IbgeSource)

    def jobs(self) -> list[Job]:
        return [
            Job("agenda_fixa", timedelta(hours=24), self._fixed),
            Job("forexfactory", timedelta(hours=1), self._ff),
            Job("ibge", timedelta(hours=6), self._ibge),
            Job("sgs", timedelta(hours=1), self._sgs),
            Job("ptax", timedelta(minutes=10), self._ptax),
            Job("focus", timedelta(hours=12), self._focus),
        ]

    def _fixed(self, first: bool) -> int:
        return store.upsert_events(self.conn, fixed.load(self.calendar_file))

    def _ff(self, first: bool) -> int:
        return store.upsert_events(self.conn, self.ff.fetch())

    def _ibge(self, first: bool) -> int:
        today = date.today()
        return store.upsert_events(self.conn, self.ibge.fetch(today - timedelta(days=60), today + timedelta(days=150)))

    def _sgs(self, first: bool) -> int:
        today = date.today()
        return store.upsert_points(self.conn, self.bcb.sgs(today - timedelta(days=400 if first else 60), today))

    def _ptax(self, first: bool) -> int:
        today = date.today()
        return store.upsert_points(self.conn, self.bcb.ptax(today - timedelta(days=365 if first else 5), today))

    def _focus(self, first: bool) -> int:
        since = date.today() - timedelta(days=400 if first else 15)
        return store.upsert_expectations(self.conn, self.bcb.focus_ipca(since))


def run_due(jobs: list[Job], conn, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    for job in jobs:
        if job.last and now - job.last < job.every:
            continue
        job.last = now
        try:
            n = job.run(not job.done_once)
            job.done_once = True
            log.info("macro sincronizado", extra=log_fields(fonte=job.name, linhas=n))
        except Exception:
            conn.rollback()
            log.exception("falha na coleta macro", extra=log_fields(fonte=job.name))


def loop(collector: MacroCollector, should_stop: Callable[[], bool], tick_seconds: float = 30) -> None:
    jobs = collector.jobs()
    while not should_stop():
        run_due(jobs, collector.conn)
        waited = 0.0
        while waited < tick_seconds and not should_stop():
            time.sleep(1.0)
            waited += 1.0
