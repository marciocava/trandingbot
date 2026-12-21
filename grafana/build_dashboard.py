"""Gera grafana/dashboards/painel-decisao.json (o painel de decisão do robô).

Edite aqui e rode:  python grafana/build_dashboard.py
O teste tests/test_dashboard.py confere que o JSON commitado está em dia.
"""

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards" / "painel-decisao.json"
DS = {"type": "grafana-postgresql-datasource", "uid": "trbot-db"}

WIN_EXTERNOS = ["WIN$", "NQ=F", "ES=F", "BTCUSDT"]
WIN_PESOS = ["WIN$", "PETR4", "VALE3", "ITUB4", "BBDC4", "BBAS3"]
WDO_DRIVERS = ["WDO$", "DX-Y.NYB", "USDBRL=X", "BTCUSDT"]
COMMODITIES = ["CL=F", "BZ=F", "TIO=F"]
DI = ["DI1F28", "DI1F31"]
PLACAR = ["WIN$", "WDO$", "NQ=F", "ES=F", "DX-Y.NYB", "BTCUSDT", "PETR4", "VALE3", "ITUB4", "CL=F", "TIO=F"]

CORR_WIN = [
    ("WIN$", "NQ=F"),
    ("WIN$", "ES=F"),
    ("WIN$", "BTCUSDT"),
    ("WIN$", "PETR4"),
    ("WIN$", "VALE3"),
    ("WIN$", "DI1F28"),
]
CORR_WDO = [("WDO$", "DX-Y.NYB"), ("WDO$", "USDBRL=X"), ("WDO$", "BTCUSDT"), ("WDO$", "DI1F28"), ("WDO$", "WIN$")]

LABELS = {
    "WIN$": "WIN (mini índice)",
    "WDO$": "WDO (mini dólar)",
    "NQ=F": "Nasdaq futuro",
    "ES=F": "S&P 500 futuro",
    "BTCUSDT": "Bitcoin",
    "DX-Y.NYB": "DXY (força do dólar)",
    "USDBRL=X": "Dólar à vista (USD/BRL)",
    "CL=F": "Petróleo WTI",
    "BZ=F": "Petróleo Brent",
    "TIO=F": "Minério de ferro",
    "DI1F28": "DI jan/28",
    "DI1F31": "DI jan/31",
}


def _in(symbols):
    return ", ".join(f"'{s}'" for s in symbols)


def _label_sql(col="symbol"):
    cases = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in LABELS.items())
    return f"CASE {col} {cases} ELSE {col} END"


_ids = iter(range(1, 1000))


def target(sql, fmt="time_series", ref="A"):
    return {"refId": ref, "datasource": DS, "rawQuery": True, "editorMode": "code", "format": fmt, "rawSql": sql}


def panel(kind, title, x, y, w, h, targets, description="", **extra):
    p = {
        "id": next(_ids),
        "type": kind,
        "title": title,
        "description": description,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
    }
    p.update(extra)
    return p


def row(title, y):
    return {
        "id": next(_ids),
        "type": "row",
        "title": title,
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


def pct_since_start(symbols, tf="$tf"):
    """% de variação de cada ativo desde o 1º candle do período escolhido."""
    return (
        f"SELECT ts AS time, {_label_sql()} AS metric,\n"
        f"  100 * (close / first_value(close) OVER (PARTITION BY symbol ORDER BY ts) - 1) AS value\n"
        f"FROM candles\nWHERE timeframe = '{tf}' AND symbol IN ({_in(symbols)}) AND $__timeFilter(ts)\nORDER BY 1"
    )


def bps_since_start(symbols, tf="$tf"):
    """Variação de taxa (DI) em pontos-base desde o início do período."""
    return (
        f"SELECT ts AS time, {_label_sql()} || ' (pb)' AS metric,\n"
        f"  100 * (close - first_value(close) OVER (PARTITION BY symbol ORDER BY ts)) AS value\n"
        f"FROM candles\nWHERE timeframe = '{tf}' AND symbol IN ({_in(symbols)}) AND $__timeFilter(ts)\nORDER BY 1"
    )


def corr_sql(a, b):
    name = f"{LABELS.get(a, a)} x {LABELS.get(b, b)}"
    return (
        f'SELECT ts AS time, corr AS "{name}"\n'
        f"FROM trbot_rolling_corr('{a}', '{b}', '$tf', $__timeFrom()::timestamptz, $__timeTo()::timestamptz, $janela)"
    )


def ts_panel(title, x, y, w, h, targets, unit="percent", description="", overrides=None, minv=None, maxv=None):
    defaults = {"unit": unit, "custom": {"lineWidth": 1, "spanNulls": False, "showPoints": "never"}}
    if minv is not None:
        defaults["min"] = minv
    if maxv is not None:
        defaults["max"] = maxv
    return panel(
        "timeseries",
        title,
        x,
        y,
        w,
        h,
        targets,
        description,
        fieldConfig={"defaults": defaults, "overrides": overrides or []},
        options={
            "legend": {"displayMode": "list", "placement": "bottom"},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    )


def right_axis(regex):
    return {
        "matcher": {"id": "byRegexp", "options": regex},
        "properties": [
            {"id": "custom.axisPlacement", "value": "right"},
            {"id": "unit", "value": "none"},
            {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}},
        ],
    }


def build() -> dict:
    panels = []
    y = 0

    # ---------------- Agora ----------------
    panels.append(row("Agora", y))
    y += 1
    panels.append(
        panel(
            "stat",
            "Fase do pregão",
            0,
            y,
            6,
            5,
            [target("SELECT trbot_session_phase(now()) AS fase", fmt="table")],
            "09h abertura dos futuros (ajustes), 10h à vista da B3, 9h30 de Nova York (10h30 ou 11h30 de Brasília).",
            options={
                "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/^fase$/", "values": False},
                "textMode": "value",
                "colorMode": "none",
            },
        )
    )
    panels.append(
        panel(
            "stat",
            "Selic meta",
            6,
            y,
            3,
            5,
            [
                target(
                    "SELECT value AS selic FROM macro_series WHERE series = 'selic_meta' ORDER BY ts DESC LIMIT 1",
                    fmt="table",
                )
            ],
            "Banco Central (SGS 432).",
            fieldConfig={"defaults": {"unit": "percent", "decimals": 2}, "overrides": []},
            options={"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "colorMode": "none"},
        )
    )
    panels.append(
        panel(
            "stat",
            "PTAX",
            9,
            y,
            3,
            5,
            [
                target(
                    "SELECT value AS ptax FROM macro_series WHERE series = 'ptax_venda' ORDER BY ts DESC LIMIT 1",
                    fmt="table",
                )
            ],
            "Último boletim (venda), Banco Central. Boletins às 10h, 11h, 12h e 13h; o de fechamento é a média deles.",
            fieldConfig={"defaults": {"unit": "none", "decimals": 4}, "overrides": []},
            options={"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "colorMode": "none"},
        )
    )
    panels.append(
        panel(
            "table",
            "Próximos eventos de alto impacto",
            12,
            y,
            12,
            5,
            [
                target(
                    'SELECT ts AS "Quando", country AS "País", title AS "Evento", forecast AS "Consenso"\n'
                    "FROM econ_events WHERE ts >= now() - INTERVAL '30 minutes' AND impact = 'High'\n"
                    "  AND country IN ('BRL', 'USD') ORDER BY ts LIMIT 3",
                    fmt="table",
                )
            ],
            "Perto desses horários o book esvazia e o preço pode saltar.",
            fieldConfig={"defaults": {}, "overrides": []},
            options={"cellHeight": "sm"},
        )
    )
    y += 5
    placar_sql = (
        f"SELECT {_label_sql()} AS ativo, 100 * (last(close, ts) / first(close, ts) - 1) AS variacao\n"
        f"FROM candles WHERE timeframe = 'M5' AND symbol IN ({_in(PLACAR)}) AND $__timeFilter(ts)\n"
        f"GROUP BY symbol ORDER BY array_position(ARRAY[{_in(PLACAR)}], symbol)"
    )
    panels.append(
        panel(
            "stat",
            "Placar do período (variação %)",
            0,
            y,
            18,
            4,
            [target(placar_sql, fmt="table")],
            "Variação desde o início do período escolhido no topo (padrão: hoje).",
            fieldConfig={
                "defaults": {
                    "unit": "percent",
                    "decimals": 2,
                    "color": {"mode": "thresholds"},
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [{"color": "red", "value": None}, {"color": "green", "value": 0}],
                    },
                },
                "overrides": [],
            },
            options={
                "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/^variacao$/", "values": True},
                "textMode": "value_and_name",
                "colorMode": "background",
                "graphMode": "none",
            },
        )
    )
    di_sql = (
        f"SELECT {_label_sql()} AS ativo, 100 * (last(close, ts) - first(close, ts)) AS pb\n"
        f"FROM candles WHERE timeframe = 'M5' AND symbol IN ({_in(DI)}) AND $__timeFilter(ts)\n"
        "GROUP BY symbol ORDER BY symbol"
    )
    panels.append(
        panel(
            "stat",
            "DI futuro (pontos-base)",
            18,
            y,
            6,
            4,
            [target(di_sql, fmt="table")],
            "DI subindo (vermelho) costuma pesar no WIN e ajudar o WDO.",
            fieldConfig={
                "defaults": {
                    "unit": "none",
                    "decimals": 1,
                    "color": {"mode": "thresholds"},
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [{"color": "green", "value": None}, {"color": "red", "value": 0}],
                    },
                },
                "overrides": [],
            },
            options={
                "reduceOptions": {"calcs": ["lastNotNull"], "fields": "/^pb$/", "values": True},
                "textMode": "value_and_name",
                "colorMode": "background",
                "graphMode": "none",
            },
        )
    )
    y += 4

    # ---------------- Mapa de risco ----------------
    panels.append(row("Mapa de risco do dia (agenda econômica)", y))
    y += 1
    agenda_sql = (
        'SELECT ts AS "Quando", country AS "País", title AS "Evento", impact AS "Impacto",\n'
        '  forecast AS "Consenso", previous AS "Anterior"\n'
        "FROM econ_events\n"
        "WHERE ts >= (date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo')\n"
        "  AND ts < now() + INTERVAL '$dias days' AND country IN ($pais) AND impact IN ($impacto)\n"
        "ORDER BY ts"
    )
    impact_colors = {
        "matcher": {"id": "byName", "options": "Impacto"},
        "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-background"}},
            {
                "id": "mappings",
                "value": [
                    {
                        "type": "value",
                        "options": {
                            "High": {"color": "red", "text": "Alto", "index": 0},
                            "Medium": {"color": "orange", "text": "Médio", "index": 1},
                            "Low": {"color": "transparent", "text": "Baixo", "index": 2},
                            "Holiday": {"color": "purple", "text": "Feriado", "index": 3},
                        },
                    }
                ],
            },
        ],
    }
    panels.append(
        panel(
            "table",
            "Agenda: Brasil e EUA",
            0,
            y,
            14,
            10,
            [target(agenda_sql, fmt="table")],
            "Juros (Copom, FOMC), inflação (IPCA, IPCA-15, CPI, PCE), emprego (Payroll) e atividade (PIB). "
            "O que move o preço é a surpresa contra o consenso. EUA: Forex Factory. Brasil: IBGE e BC.",
            fieldConfig={"defaults": {}, "overrides": [impact_colors]},
            options={"showHeader": True, "cellHeight": "sm"},
        )
    )
    panels.append(
        panel(
            "table",
            "IPCA: divulgado x Focus",
            14,
            y,
            10,
            10,
            [
                target(
                    'SELECT to_char(mes, \'MM/YYYY\') AS "Mês", divulgado AS "IPCA %",\n'
                    '  consenso_focus AS "Focus %", surpresa AS "Surpresa"\n'
                    "FROM v_ipca_surpresa ORDER BY mes DESC LIMIT 12",
                    fmt="table",
                )
            ],
            "Surpresa em pontos percentuais. Positiva (inflação acima do esperado) costuma subir o DI "
            "e derrubar a bolsa.",
            fieldConfig={
                "defaults": {},
                "overrides": [
                    {
                        "matcher": {"id": "byName", "options": "Surpresa"},
                        "properties": [
                            {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                            {"id": "color", "value": {"mode": "thresholds"}},
                            {
                                "id": "thresholds",
                                "value": {
                                    "mode": "absolute",
                                    "steps": [{"color": "green", "value": None}, {"color": "red", "value": 0.0001}],
                                },
                            },
                        ],
                    }
                ],
            },
        )
    )
    y += 10

    # ---------------- WIN ----------------
    panels.append(row("WIN: termômetros (variação % no período)", y))
    y += 1
    panels.append(
        ts_panel(
            "WIN x Nasdaq, S&P e Bitcoin",
            0,
            y,
            12,
            9,
            [target(pct_since_start(WIN_EXTERNOS))],
            description="Apetite a risco global. Dados do Yahoo chegam com atraso de alguns minutos.",
        )
    )
    panels.append(
        ts_panel(
            "WIN x pesos-pesados do Ibovespa",
            12,
            y,
            12,
            9,
            [target(pct_since_start(WIN_PESOS))],
            description="Petrobras, Vale e grandes bancos puxam o índice.",
        )
    )
    y += 9
    panels.append(
        ts_panel(
            "WIN x curva de juros (DI)",
            0,
            y,
            12,
            9,
            [target(pct_since_start(["WIN$"]), ref="A"), target(bps_since_start(DI), ref="B")],
            description="DI disparando (eixo da direita, pontos-base) é o principal inimigo do WIN.",
            overrides=[right_axis(r".*\(pb\)$")],
        )
    )
    panels.append(
        ts_panel(
            "Commodities: petróleo e minério",
            12,
            y,
            12,
            9,
            [target(pct_since_start(["WIN$", *COMMODITIES], tf="M5"))],
            description="Petróleo (PETR4) e minério (VALE3) caindo forte lá fora dificultam alta do WIN. Sempre em M5.",
        )
    )
    y += 9

    # ---------------- WDO ----------------
    panels.append(row("WDO: termômetros", y))
    y += 1
    panels.append(
        ts_panel(
            "WDO x DXY, dólar à vista e Bitcoin (variação %)",
            0,
            y,
            12,
            9,
            [target(pct_since_start(WDO_DRIVERS))],
            description="Aversão a risco lá fora (DXY subindo) costuma fortalecer o dólar contra o real.",
        )
    )
    ptax_sql = (
        "SELECT ts AS time, 'WDO' AS metric, close AS value FROM candles\n"
        "WHERE timeframe = '$tf' AND symbol = 'WDO$' AND $__timeFilter(ts)\n"
        "UNION ALL\n"
        "SELECT ts, 'PTAX x 1000 (' || tag || ')', value * 1000 FROM macro_series\n"
        "WHERE series = 'ptax_venda' AND $__timeFilter(ts)\nORDER BY 1"
    )
    ptax_points = {
        "matcher": {"id": "byRegexp", "options": "^PTAX.*"},
        "properties": [
            {"id": "custom.drawStyle", "value": "points"},
            {"id": "custom.pointSize", "value": 9},
        ],
    }
    panels.append(
        ts_panel(
            "WDO x PTAX (boletins do BC)",
            12,
            y,
            12,
            9,
            [target(ptax_sql)],
            unit="none",
            description="Formação da PTAX nas janelas de 10h, 11h, 12h e 13h. "
            "Pesa mais no fim do mês (vencimento do WDO).",
            overrides=[ptax_points],
        )
    )
    y += 9
    panels.append(
        ts_panel(
            "WDO x curva de juros (DI)",
            0,
            y,
            12,
            8,
            [target(pct_since_start(["WDO$"]), ref="A"), target(bps_since_start(DI), ref="B")],
            description="DI subindo costuma vir com WDO subindo.",
            overrides=[right_axis(r".*\(pb\)$")],
        )
    )
    panels.append(
        panel(
            "text",
            "Fluxo de ordens e grandes players (próxima etapa)",
            12,
            y,
            12,
            8,
            [],
            options={
                "mode": "markdown",
                "content": (
                    "**Ainda não entra no painel:**\n\n"
                    "- *Corretoras agredindo no Times & Trades*: a ponte MT5 não recebe a corretora de cada negócio. "
                    "Precisa de um feed de market data com identificação de corretora (ex. Profit/Nelogica ou Cedro).\n"
                    "- *Saldo de estrangeiros*: a B3 publica com um dia de atraso; dá para coletar depois.\n"
                    "- *Leilões de swap e linha do BC* e *balança comercial*: entram na agenda numa próxima etapa.\n\n"
                    "Use o Times & Trades e o book no seu home broker para essa leitura por enquanto."
                ),
            },
        )
    )
    y += 8

    # ---------------- Correlação ----------------
    panels.append(row("Correlação móvel dos retornos (−1 a +1)", y))
    y += 1
    letters = "ABCDEFGHIJ"
    panels.append(
        ts_panel(
            "WIN: correlação com cada termômetro",
            0,
            y,
            12,
            9,
            [target(corr_sql(a, b), ref=letters[i]) for i, (a, b) in enumerate(CORR_WIN)],
            unit="none",
            description="Janela de $janela candles do tempo gráfico escolhido. Perto de +1: andam juntos; "
            "perto de −1: andam ao contrário; perto de 0: sem relação agora.",
            minv=-1,
            maxv=1,
        )
    )
    panels.append(
        ts_panel(
            "WDO: correlação com cada termômetro",
            12,
            y,
            12,
            9,
            [target(corr_sql(a, b), ref=letters[i]) for i, (a, b) in enumerate(CORR_WDO)],
            unit="none",
            description="Mesma leitura do painel ao lado, para o mini dólar.",
            minv=-1,
            maxv=1,
        )
    )
    y += 9

    # ---------------- Bitcoin ----------------
    panels.append(row("Bitcoin", y))
    y += 1
    panels.append(
        ts_panel(
            "Bitcoin (USDT)",
            0,
            y,
            24,
            7,
            [
                target(
                    'SELECT ts AS time, close AS "BTC/USDT" FROM candles\n'
                    "WHERE source = 'binance' AND symbol = 'BTCUSDT' AND timeframe = '$tf'\n"
                    "  AND $__timeFilter(ts) ORDER BY 1"
                )
            ],
            unit="currencyUSD",
            description="Termômetro de risco que negocia 24h: ajuda a ler o humor antes da abertura.",
        )
    )

    annotations = [
        {
            "builtIn": 1,
            "datasource": {"type": "grafana", "uid": "-- Grafana --"},
            "enable": True,
            "hide": True,
            "iconColor": "rgba(0, 211, 255, 1)",
            "name": "Annotations & Alerts",
            "type": "dashboard",
        },
        {
            "name": "Eventos de alto impacto",
            "datasource": DS,
            "enable": True,
            "iconColor": "red",
            "target": target(
                "SELECT ts AS time, title || ' (' || country || ')' AS text, impact AS tags\n"
                "FROM econ_events WHERE $__timeFilter(ts) AND impact = 'High' AND country IN ('BRL', 'USD')",
                fmt="table",
            ),
        },
        {
            "name": "Janelas do pregão",
            "datasource": DS,
            "enable": True,
            "iconColor": "blue",
            "target": target(
                "SELECT (d::date + j.hm) AT TIME ZONE j.tz AS time, j.txt AS text, 'pregão' AS tags\n"
                "FROM generate_series(($__timeFrom()::timestamptz AT TIME ZONE 'America/Sao_Paulo')::date,\n"
                "                     ($__timeTo()::timestamptz AT TIME ZONE 'America/Sao_Paulo')::date,\n"
                "                     INTERVAL '1 day') AS d\n"
                "CROSS JOIN (VALUES (time '09:00', 'America/Sao_Paulo', 'Abertura WIN/WDO'),\n"
                "                   (time '10:00', 'America/Sao_Paulo', 'Abertura do à vista (B3)'),\n"
                "                   (time '09:30', 'America/New_York', 'Abertura de Nova York')) AS j(hm, tz, txt)\n"
                "WHERE extract(isodow FROM d) < 6",
                fmt="table",
            ),
        },
    ]

    def custom_var(name, label, options, current, multi=False):
        opts = [{"text": t, "value": v, "selected": v == current} for t, v in options]
        cur = next(o for o in opts if o["value"] == current)
        return {
            "type": "custom",
            "name": name,
            "label": label,
            "query": ",".join(f"{t} : {v}" for t, v in options),
            "options": opts,
            "current": {"text": cur["text"], "value": cur["value"]},
            "multi": multi,
            "includeAll": False,
            "hide": 0,
        }

    def multi_var(name, label, options, selected):
        opts = [{"text": t, "value": v, "selected": v in selected} for t, v in options]
        return {
            "type": "custom",
            "name": name,
            "label": label,
            "query": ",".join(f"{t} : {v}" for t, v in options),
            "options": opts,
            "current": {
                "text": [t for t, v in options if v in selected],
                "value": [v for _, v in options if v in selected],
            },
            "multi": True,
            "includeAll": False,
            "hide": 0,
        }

    templating = [
        custom_var("tf", "Tempo gráfico", [("1 min", "M1"), ("5 min", "M5"), ("1 hora", "H1")], "M1"),
        custom_var("janela", "Janela da correlação", [("15", "15"), ("30", "30"), ("60", "60"), ("120", "120")], "30"),
        multi_var(
            "pais",
            "Países na agenda",
            [("Brasil", "BRL"), ("EUA", "USD"), ("China", "CNY"), ("Zona do euro", "EUR"), ("Reino Unido", "GBP")],
            {"BRL", "USD"},
        ),
        multi_var(
            "impacto",
            "Impacto",
            [("Alto", "High"), ("Médio", "Medium"), ("Baixo", "Low"), ("Feriado", "Holiday")],
            {"High", "Medium", "Holiday"},
        ),
        custom_var("dias", "Agenda: próximos dias", [("hoje e amanhã", "2"), ("7 dias", "7"), ("30 dias", "30")], "7"),
    ]

    return {
        "uid": "trbot-decisao",
        "title": "Painel de decisão: WIN e WDO",
        "tags": ["trbot"],
        "timezone": "America/Sao_Paulo",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "1m",
        "time": {"from": "now/d", "to": "now"},
        "timepicker": {"refresh_intervals": ["30s", "1m", "5m", "15m"]},
        "schemaVersion": 39,
        "version": 1,
        "annotations": {"list": annotations},
        "templating": {"list": templating},
        "panels": panels,
    }


def render() -> str:
    global _ids
    _ids = iter(range(1, 1000))
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8")
    print(f"gerado: {OUT}")
