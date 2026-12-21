"""Calendário de divulgações do IBGE (API pública v3): IPCA, IPCA-15, PIB, desemprego...

A API devolve o horário em UTC (12:00 = 9h de Brasília, quando o IBGE divulga).
"""

from datetime import UTC, date, datetime

import httpx

from .models import EconEvent

URL = "https://servicodados.ibge.gov.br/api/v3/calendario/"

# título exato no IBGE -> (nome curto, impacto)
WATCH = {
    "Índice Nacional de Preços ao Consumidor Amplo": ("IPCA", "High"),
    "Índice Nacional de Preços ao Consumidor Amplo 15": ("IPCA-15", "High"),
    "Sistema de Contas Nacionais Trimestrais": ("PIB trimestral", "High"),
    "Pesquisa Nacional por Amostra de Domicílios Contínua Mensal": ("Desemprego (PNAD Contínua)", "Medium"),
    "Pesquisa Mensal de Serviços": ("Serviços (PMS)", "Medium"),
    "Pesquisa Mensal de Comércio": ("Varejo (PMC)", "Medium"),
    "Pesquisa Industrial Mensal: Produção Física - Brasil": ("Produção industrial (PIM)", "Medium"),
}


def parse(items: list[dict]) -> list[EconEvent]:
    out = []
    for it in items:
        hit = WATCH.get((it.get("titulo") or "").strip())
        if not hit:
            continue
        try:
            ts = datetime.strptime(it["data_divulgacao"], "%d/%m/%Y %H:%M:%S").replace(tzinfo=UTC)
        except (KeyError, ValueError):
            continue
        name, impact = hit
        m, y = it.get("mes_referencia_inicio"), it.get("ano_referencia_inicio")
        ref = f" ({int(m):02d}/{y})" if m and y else ""
        out.append(
            EconEvent(
                source="ibge",
                event_key=str(it.get("id") or f"{name}|{ts.date()}"),
                ts=ts,
                country="BRL",
                title=name + ref,
                impact=impact,
            )
        )
    return out


class IbgeSource:
    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=60, headers={"User-Agent": "trbot/0.1"})

    def fetch(self, start: date, end: date) -> list[EconEvent]:
        out, page = [], 1
        while True:
            params = {"qtd": 100, "page": page, "de": f"{start:%m-%d-%Y}", "ate": f"{end:%m-%d-%Y}"}
            resp = self.client.get(URL, params=params)
            resp.raise_for_status()
            body = resp.json()
            out.extend(parse(body.get("items", [])))
            if not body.get("nextPage") or page >= int(body.get("totalPages") or 1) or page >= 20:
                return out
            page += 1
