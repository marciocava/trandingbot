"""Banco Central: Selic meta, IPCA e IPCA-15 (SGS), PTAX por boletim e Focus (Olinda)."""

from datetime import UTC, date, datetime, time
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx

from .models import Expectation, MacroPoint

BRT = ZoneInfo("America/Sao_Paulo")
# Por intervalo de datas: o atalho /ultimos/N só aceita N entre 1 e 99.
SGS_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{id}/dados"
OLINDA = "https://olinda.bcb.gov.br/olinda/servico"

# nome da série no banco -> código SGS
SGS_SERIES = {"selic_meta": 432, "ipca_mensal": 433, "ipca15_mensal": 7478}


def odata_url(base: str, params: dict[str, str]) -> str:
    """O Olinda não aceita "+" no lugar de espaço no $filter: codifica como %20."""
    return f"{base}?{urlencode(params, quote_via=quote)}"


def _br_date(s: str) -> date:
    d, m, y = s.split("/")
    return date(int(y), int(m), int(d))


def parse_sgs(series: str, rows: list[dict]) -> list[MacroPoint]:
    out = []
    for r in rows:
        try:
            ts = datetime.combine(_br_date(r["data"]), time(0), BRT).astimezone(UTC)
            out.append(MacroPoint(series, ts, float(r["valor"])))
        except (KeyError, ValueError):
            continue
    return out


def parse_ptax(rows: list[dict]) -> list[MacroPoint]:
    out = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(r["dataHoraCotacao"]).replace(tzinfo=BRT).astimezone(UTC)
        except (KeyError, ValueError):
            continue
        tag = r.get("tipoBoletim") or ""
        out.append(MacroPoint("ptax_venda", ts, float(r["cotacaoVenda"]), tag))
        out.append(MacroPoint("ptax_compra", ts, float(r["cotacaoCompra"]), tag))
    return out


def parse_focus(rows: list[dict], indicator: str = "IPCA") -> list[Expectation]:
    out = []
    for r in rows:
        try:
            m, y = r["DataReferencia"].split("/")
            out.append(
                Expectation(
                    indicator=indicator,
                    ref_month=date(int(y), int(m), 1),
                    survey_date=date.fromisoformat(r["Data"]),
                    median=float(r["Mediana"]),
                    mean=float(r["Media"]) if r.get("Media") is not None else None,
                    respondents=r.get("numeroRespondentes"),
                )
            )
        except (KeyError, ValueError, TypeError):
            continue
    return out


class BcbSource:
    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=60, headers={"User-Agent": "trbot/0.1"})

    def sgs(self, start: date, end: date) -> list[MacroPoint]:
        out = []
        params = {"formato": "json", "dataInicial": f"{start:%d/%m/%Y}", "dataFinal": f"{end:%d/%m/%Y}"}
        for name, code in SGS_SERIES.items():
            resp = self.client.get(SGS_URL.format(id=code), params=params)
            if resp.status_code == 404:  # série sem dado no intervalo
                continue
            resp.raise_for_status()
            out.extend(parse_sgs(name, resp.json()))
        return out

    def ptax(self, start: date, end: date) -> list[MacroPoint]:
        url = (
            f"{OLINDA}/PTAX/versao/v1/odata/"
            "CotacaoMoedaPeriodo(moeda=@moeda,dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)"
        )
        params = {
            "@moeda": "'USD'",
            "@dataInicial": f"'{start:%m-%d-%Y}'",
            "@dataFinalCotacao": f"'{end:%m-%d-%Y}'",
            "$format": "json",
        }
        resp = self.client.get(odata_url(url, params))
        resp.raise_for_status()
        return parse_ptax(resp.json().get("value", []))

    def focus_ipca(self, since: date) -> list[Expectation]:
        url = f"{OLINDA}/Expectativas/versao/v1/odata/ExpectativaMercadoMensais"
        params = {
            "$filter": f"Indicador eq 'IPCA' and baseCalculo eq 0 and Data ge '{since.isoformat()}'",
            "$orderby": "Data desc",
            "$top": "5000",
            "$format": "json",
        }
        resp = self.client.get(odata_url(url, params))
        resp.raise_for_status()
        return parse_focus(resp.json().get("value", []))
