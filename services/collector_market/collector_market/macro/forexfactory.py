"""Agenda econômica semanal do Forex Factory (feed JSON público, sem chave).

Traz horário, impacto, consenso (forecast) e anterior. O feed gratuito não traz
o número divulgado (actual): a surpresa dos dados americanos fica para uma
fonte paga. O feed limita pedidos frequentes: o coletor busca no máximo de hora
em hora.
"""

import logging
from datetime import datetime

import httpx

from .models import EconEvent

log = logging.getLogger(__name__)

BASE_URL = "https://nfs.faireconomy.media"
FEEDS = ("ff_calendar_thisweek.json", "ff_calendar_nextweek.json")
# EUA inteiro; de fora, só o que costuma mexer com o risco global
KEEP = {"USD": {"High", "Medium", "Low", "Holiday"}, "EUR": {"High"}, "CNY": {"High", "Medium"}, "GBP": {"High"}}


def parse(rows: list[dict]) -> list[EconEvent]:
    out = []
    for r in rows:
        country = r.get("country") or ""
        impact = r.get("impact") or "Low"
        if impact not in KEEP.get(country, set()):
            continue
        try:
            ts = datetime.fromisoformat(r["date"])
        except (KeyError, ValueError):
            continue
        if ts.tzinfo is None:
            continue
        title = (r.get("title") or "").strip()
        out.append(
            EconEvent(
                source="forexfactory",
                # O dia (no fuso de NY) entra na chave: se o horário mudar, o evento é atualizado
                event_key=f"{country}|{title}|{ts.date().isoformat()}",
                ts=ts,
                country=country,
                title=title,
                impact=impact,
                forecast=(r.get("forecast") or None),
                previous=(r.get("previous") or None),
            )
        )
    return out


class ForexFactorySource:
    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=BASE_URL, timeout=30, headers={"User-Agent": "trbot/0.1"})

    def fetch(self) -> list[EconEvent]:
        events = []
        for feed in FEEDS:
            resp = self.client.get(f"/{feed}")
            if resp.status_code == 404:  # a semana seguinte só aparece perto do fim de semana
                continue
            resp.raise_for_status()
            try:
                rows = resp.json()
            except ValueError:
                log.warning("forexfactory respondeu sem JSON (limite de pedidos?)")
                continue
            events.extend(parse(rows))
        return events
