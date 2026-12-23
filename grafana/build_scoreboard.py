"""Gera grafana/dashboards/placar-robo.json (resultado do robô na demo e backtest).

Edite aqui e rode:  python grafana/build_scoreboard.py
"""

import json
from itertools import count
from pathlib import Path

OUT = Path(__file__).parent / "dashboards" / "placar-robo.json"
DS = {"type": "grafana-postgresql-datasource", "uid": "trbot-db"}
HOJE = "(date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo')"
REAIS = {"unit": "currencyBRL", "decimals": 2}
RED_GREEN = {
    "color": {"mode": "thresholds"},
    "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 0}]},
}


def build() -> dict:
    ids = count(1)

    def panel(kind, title, x, y, w, h, sql, description="", fmt="table", defaults=None, overrides=None, **options):
        target = {
            "refId": "A",
            "datasource": DS,
            "rawQuery": True,
            "editorMode": "code",
            "format": fmt,
            "rawSql": sql,
        }
        return {
            "id": next(ids),
            "type": kind,
            "title": title,
            "description": description,
            "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [target],
            "fieldConfig": {"defaults": defaults or {}, "overrides": overrides or []},
            "options": options,
        }

    def stat(title, x, w, sql, description="", defaults=None):
        reduce = {"calcs": ["lastNotNull"], "fields": "/.*/", "values": False}
        return panel(
            "stat", title, x, 0, w, 4, sql, description, defaults=defaults, reduceOptions=reduce, colorMode="value"
        )

    def money(*names):
        props = [{"id": "unit", "value": "currencyBRL"}, {"id": "decimals", "value": 2}]
        return [{"matcher": {"id": "byName", "options": n}, "properties": props} for n in names]

    line = {**REAIS, "custom": {"lineWidth": 2, "showPoints": "auto", "drawStyle": "line", "spanNulls": True}}
    legend = {"displayMode": "list", "placement": "bottom"}
    closed = "FROM v_bot_trades WHERE exit_ts IS NOT NULL AND strategy <> 'teste'"
    panels = [
        stat(
            "Resultado hoje",
            0,
            6,
            f"SELECT coalesce(sum(result), 0) AS r {closed} AND exit_ts >= {HOJE}",
            "Conta demo, operações fechadas, já com os custos que a corretora informa.",
            {**REAIS, **RED_GREEN},
        ),
        stat(
            "Resultado total",
            6,
            6,
            f"SELECT coalesce(sum(result), 0) AS r {closed}",
            "Sem as ordens de teste manuais.",
            {**REAIS, **RED_GREEN},
        ),
        stat("Operações fechadas", 12, 4, f"SELECT count(*) AS n {closed}"),
        stat(
            "Acerto",
            16,
            4,
            f"SELECT 100.0 * count(*) FILTER (WHERE result > 0) / nullif(count(*), 0) AS p {closed}",
            "Acerto alto não garante lucro: depende também do tamanho dos ganhos e das perdas.",
            {"unit": "percent", "decimals": 0},
        ),
        stat(
            "Situação",
            20,
            4,
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM bot_state WHERE key = 'pausado' AND value = 'sim')"
            " THEN 'Pausado' ELSE 'Liberado' END AS s",
            "Muda com os comandos trader pausar e trader retomar. O modo automático fica em TRADER_AUTO, no Coolify.",
        ),
        panel(
            "timeseries",
            "Demo: resultado acumulado por estratégia",
            0,
            4,
            24,
            9,
            "SELECT exit_ts AS time, strategy || ' ' || left(symbol, 3) AS metric,\n"
            "  sum(result) OVER (PARTITION BY strategy, left(symbol, 3) ORDER BY exit_ts) AS value\n"
            f"{closed} AND $__timeFilter(exit_ts) ORDER BY 1",
            fmt="time_series",
            defaults=line,
            legend=legend,
        ),
        panel(
            "table",
            "Demo: últimas ordens",
            0,
            13,
            24,
            9,
            'SELECT o.ts AS "Quando", o.strategy AS "Estratégia", coalesce(o.symbol, o.root) AS "Ativo",\n'
            "  CASE o.side WHEN 'buy' THEN 'compra' ELSE 'venda' END AS \"Lado\", o.status AS \"Situação\",\n"
            '  t.entry_price AS "Entrada", t.exit_price AS "Saída",\n'
            '  CASE WHEN t.exit_ts IS NOT NULL THEN t.result END AS "Resultado", o.message AS "Mensagem"\n'
            "FROM bot_orders o LEFT JOIN v_bot_trades t ON t.position_id = o.position_id\n"
            "ORDER BY o.ts DESC LIMIT 50",
            overrides=money("Resultado"),
        ),
        panel(
            "table",
            "Backtest: cada estratégia no histórico (1 contrato)",
            0,
            22,
            24,
            11,
            'SELECT strategy AS "Estratégia", root AS "Ativo",\n'
            '  status AS "Situação", trades AS "Operações",\n'
            '  round(100.0 * wins / nullif(trades, 0)) AS "Acerto %", result AS "Resultado",\n'
            '  recent_trades AS "Operações na prova", recent_result AS "Resultado na prova",\n'
            '  max_drawdown AS "Pior queda",\n'
            '  first_day AS "De", last_day AS "Até"\n'
            "FROM bot_backtests WHERE strategy !~ '_(sr|movel|15m|ema)$' ORDER BY root, strategy",
            "As variações são escolhidas só com dados até junho de 2026. A prova usa de julho de 2026 em diante, "
            "que não participou da escolha. Só é aprovada quem vai bem nos dois. Custos estimados já descontados.",
            overrides=money("Resultado", "Resultado na prova", "Pior queda"),
        ),
        panel(
            "timeseries",
            "Backtest: resultado acumulado (últimos 2 anos)",
            0,
            33,
            24,
            10,
            "SELECT exit_ts AS time, strategy || ' ' || root AS metric,\n"
            "  sum(result) OVER (PARTITION BY strategy, root ORDER BY entry_ts) AS value\n"
            "FROM bot_backtest_trades WHERE exit_ts > now() - INTERVAL '2 years'\n"
            "  AND strategy !~ '_(sr|movel|15m|ema)$' ORDER BY 1",
            "Simulação. Resultado passado não garante resultado futuro.",
            fmt="time_series",
            defaults=line,
            legend=legend,
        ),
    ]
    panels[-1]["timeFrom"] = "2y"
    panels.append(
        panel(
            "table",
            "Backtest: vale mudar a estratégia? (original x versões)",
            0,
            43,
            24,
            14,
            'SELECT b.strategy AS "Versão", a.root AS "Ativo",\n'
            '  a.trades AS "Operações original", b.trades AS "Operações versão",\n'
            '  a.result AS "Resultado original", b.result AS "Resultado versão",\n'
            '  a.recent_result AS "Prova original", b.recent_result AS "Prova versão",\n'
            '  a.max_drawdown AS "Pior queda original", b.max_drawdown AS "Pior queda versão",\n'
            '  b.status AS "Situação versão"\n'
            "FROM bot_backtests a JOIN bot_backtests b ON b.root = a.root\n"
            "  AND b.strategy IN (a.strategy || '_sr', a.strategy || '_movel', a.strategy || '_15m',\n"
            "    a.strategy || '_ema')\n"
            "ORDER BY a.root, b.strategy",
            "_ema: com o filtro de tendência e o stop móvel do M5 (comparada com o mesmo nome sem _ema). "
            "_movel: mesma entrada e alvo, com stop móvel. _15m: decide no candle de 15 min. "
            "_sr: alvo antes do suporte ou da resistência do H1. Quanto mais versões testadas, maior a chance de "
            "uma parecer boa por sorte.",
            overrides=money(
                "Resultado original",
                "Resultado versão",
                "Prova original",
                "Prova versão",
                "Pior queda original",
                "Pior queda versão",
            ),
        )
    )
    panels.append(
        panel(
            "table",
            "Por que o robô entrou ou não",
            0,
            57,
            24,
            10,
            'SELECT ts AS "Quando", strategy AS "Estratégia", root AS "Ativo",\n'
            "  CASE side WHEN 'buy' THEN 'compra' ELSE 'venda' END AS \"Lado\",\n"
            "  CASE WHEN accepted THEN 'entrou' ELSE 'não entrou' END AS \"Decisão\", reason AS \"Motivo\",\n"
            '  round(volume_ratio::numeric, 2) AS "Volume / média", macro AS "Detalhes"\n'
            "FROM bot_decisions ORDER BY ts DESC LIMIT 100",
            "Rompimento com volume: uma linha por candle que rompeu o topo ou o fundo dos 20 anteriores. "
            "Estratégias _sr: uma linha por sinal, com o suporte ou a resistência que mexeu no alvo. "
            "Demais: só as entradas barradas pela tendência do M5.",
        )
    )
    return {
        "uid": "trbot-placar",
        "title": "Placar do robô (conta demo)",
        "tags": ["trbot"],
        "timezone": "America/Sao_Paulo",
        "editable": True,
        "refresh": "1m",
        "time": {"from": "now-30d", "to": "now"},
        "schemaVersion": 39,
        "version": 1,
        "panels": panels,
    }


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8")
    print(f"gerado: {OUT}")
