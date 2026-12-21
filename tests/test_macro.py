from datetime import UTC, date, datetime, timedelta

import httpx

from collector_market.macro import bcb, fixed, forexfactory, ibge
from collector_market.macro.runner import Job, run_due

FF_ROWS = [
    {
        "title": "CB Consumer Confidence",
        "country": "USD",
        "date": "2026-12-22T10:00:00-05:00",
        "impact": "Medium",
        "forecast": "101.6",
        "previous": "103.3",
    },
    {
        "title": "CBI Realized Sales",
        "country": "GBP",
        "date": "2026-12-21T06:00:00-05:00",
        "impact": "Low",
        "forecast": "8",
        "previous": "9",
    },
    {
        "title": "Non-Farm Employment Change",
        "country": "USD",
        "date": "2027-01-08T08:30:00-05:00",
        "impact": "High",
        "forecast": "",
        "previous": "150K",
    },
    {"title": "sem data", "country": "USD", "impact": "High"},
]


def test_forexfactory_parse_filters_and_keys():
    ev = forexfactory.parse(FF_ROWS)
    assert [e.title for e in ev] == ["CB Consumer Confidence", "Non-Farm Employment Change"]
    cc = ev[0]
    assert cc.ts == datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    assert cc.event_key == "USD|CB Consumer Confidence|2026-12-22"
    assert cc.forecast == "101.6" and cc.previous == "103.3"
    assert ev[1].forecast is None  # vazio vira nulo


def test_forexfactory_source_skips_missing_week_and_non_json():
    def handler(req):
        if req.url.path.endswith("thisweek.json"):
            return httpx.Response(200, json=FF_ROWS)
        return httpx.Response(404)

    src = forexfactory.ForexFactorySource(httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))
    assert len(src.fetch()) == 2

    html = httpx.MockTransport(lambda req: httpx.Response(200, text="<html>Request Denied</html>"))
    assert forexfactory.ForexFactorySource(httpx.Client(base_url="https://x", transport=html)).fetch() == []


def test_sgs_ptax_focus_parsers():
    pts = bcb.parse_sgs("ipca15_mensal", [{"data": "01/11/2026", "valor": "0.22"}, {"data": "x", "valor": "1"}])
    assert len(pts) == 1 and pts[0].value == 0.22
    assert pts[0].ts == datetime(2026, 11, 1, 3, 0, tzinfo=UTC)  # meia-noite de Brasília

    ptax = bcb.parse_ptax(
        [
            {
                "cotacaoCompra": 5.7235,
                "cotacaoVenda": 5.7241,
                "dataHoraCotacao": "2026-12-17 10:05:13.118748",
                "tipoBoletim": "Abertura",
            }
        ]
    )
    assert {p.series for p in ptax} == {"ptax_venda", "ptax_compra"}
    venda = next(p for p in ptax if p.series == "ptax_venda")
    assert venda.value == 5.7241 and venda.tag == "Abertura"
    assert venda.ts.astimezone(UTC).hour == 13

    focus = bcb.parse_focus(
        [
            {
                "Indicador": "IPCA",
                "Data": "2026-12-18",
                "DataReferencia": "12/2028",
                "Media": 0.4455,
                "Mediana": 0.473,
                "numeroRespondentes": 107,
                "baseCalculo": 0,
            }
        ]
    )
    assert focus[0].ref_month == date(2028, 12, 1) and focus[0].survey_date == date(2026, 12, 18)
    assert focus[0].median == 0.473


def test_bcb_ptax_request_uses_odata_params():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"value": []})

    src = bcb.BcbSource(httpx.Client(transport=httpx.MockTransport(handler)))
    assert src.ptax(date(2026, 12, 1), date(2026, 12, 21)) == []
    assert "CotacaoMoedaPeriodo" in seen["url"] and "12-01-2026" in seen["url"]

    assert src.focus_ipca(date(2026, 12, 1)) == []
    # o Olinda rejeita "+" como espaço no $filter
    assert "Indicador%20eq%20%27IPCA%27" in seen["url"] and "+" not in seen["url"]


def test_sgs_request_uses_date_range():
    seen = []

    def handler(req):
        seen.append(req.url)
        return httpx.Response(200, json=[{"data": "01/11/2026", "valor": "0.36"}])

    pts = bcb.BcbSource(httpx.Client(transport=httpx.MockTransport(handler))).sgs(date(2025, 11, 1), date(2026, 12, 21))
    assert {p.series for p in pts} == {"selic_meta", "ipca_mensal", "ipca15_mensal"}
    assert all("/ultimos/" not in u.path for u in seen)  # /ultimos/N recusa N > 99
    assert seen[0].params["dataInicial"] == "01/11/2025" and seen[0].params["dataFinal"] == "21/12/2026"


def test_ibge_parse_keeps_market_movers_only():
    items = [
        {
            "id": 1,
            "titulo": "Índice Nacional de Preços ao Consumidor Amplo 15",
            "data_divulgacao": "23/12/2026 12:00:00",
            "mes_referencia_inicio": 12,
            "ano_referencia_inicio": 2026,
        },
        {
            "id": 2,
            "titulo": "Índice Nacional de Preços ao Consumidor Amplo",
            "data_divulgacao": "12/01/2027 12:00:00",
            "mes_referencia_inicio": 12,
            "ano_referencia_inicio": 2026,
        },
        {"id": 3, "titulo": "Estatísticas do Registro Civil", "data_divulgacao": "09/12/2026 13:00:00"},
    ]
    ev = ibge.parse(items)
    assert [e.title for e in ev] == ["IPCA-15 (12/2026)", "IPCA (12/2026)"]
    assert ev[0].ts == datetime(2026, 12, 23, 12, 0, tzinfo=UTC)  # 9h de Brasília
    assert all(e.country == "BRL" and e.impact == "High" for e in ev)


def test_ibge_fetch_pages():
    pages = {
        "1": {
            "items": [{"id": 1, "titulo": "Pesquisa Mensal de Serviços", "data_divulgacao": "13/01/2027 12:00:00"}],
            "nextPage": 2,
            "totalPages": 2,
        },
        "2": {
            "items": [{"id": 2, "titulo": "Pesquisa Mensal de Comércio", "data_divulgacao": "15/01/2027 12:00:00"}],
            "nextPage": 0,
            "totalPages": 2,
        },
    }
    tr = httpx.MockTransport(lambda req: httpx.Response(200, json=pages[req.url.params["page"]]))
    ev = ibge.IbgeSource(httpx.Client(transport=tr)).fetch(date(2027, 1, 1), date(2027, 1, 31))
    assert len(ev) == 2


def test_fixed_calendar_from_repo():
    ev = fixed.load("config/calendar.yaml")
    copom = [e for e in ev if e.event_key.startswith("copom|")]
    fomc = [e for e in ev if e.event_key.startswith("fomc|")]
    assert len(copom) == 8 and len(fomc) == 8
    assert copom[0].ts.astimezone(UTC) == datetime(2027, 1, 27, 21, 30, tzinfo=UTC)
    assert fomc[0].ts.astimezone(UTC) == datetime(2027, 1, 27, 19, 0, tzinfo=UTC)  # 14h em NY (inverno)
    assert fomc[3].ts.astimezone(UTC) == datetime(2027, 6, 9, 18, 0, tzinfo=UTC)  # horário de verão
    assert fixed.load("nao-existe.yaml") == []


class FakeConn:
    def __init__(self):
        self.rollbacks = 0

    def rollback(self):
        self.rollbacks += 1


def test_run_due_respects_interval_and_isolates_failures():
    calls = []

    def ok(first):
        calls.append(("ok", first))
        return 1

    def boom(first):
        raise RuntimeError("fora do ar")

    jobs = [Job("ok", every=timedelta(hours=1), run=ok), Job("boom", every=timedelta(hours=1), run=boom)]
    conn = FakeConn()
    t0 = datetime(2026, 12, 21, 12, tzinfo=UTC)
    run_due(jobs, conn, now=t0)
    run_due(jobs, conn, now=t0.replace(minute=30))  # ainda não venceu
    run_due(jobs, conn, now=t0.replace(hour=13, minute=1))
    assert calls == [("ok", True), ("ok", False)]
    assert conn.rollbacks == 2
