import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _builder():
    spec = importlib.util.spec_from_file_location("build_dashboard", ROOT / "grafana" / "build_dashboard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_committed_dashboard_is_up_to_date():
    mod = _builder()
    committed = (ROOT / "grafana" / "dashboards" / "painel-decisao.json").read_text(encoding="utf-8")
    assert committed == mod.render(), "rode: python grafana/build_dashboard.py"


def test_dashboard_shape():
    d = json.loads(_builder().render())
    ids = [p["id"] for p in d["panels"]]
    assert len(ids) == len(set(ids))
    for p in d["panels"]:
        g = p["gridPos"]
        assert g["x"] + g["w"] <= 24
        for t in p.get("targets", []):
            assert t["datasource"]["uid"] == "trbot-db" and t["rawSql"].strip()
    sql = " ".join(t["rawSql"] for p in d["panels"] for t in p.get("targets", []))
    # BTC continua no painel
    assert "BTCUSDT" in sql
    assert {v["name"] for v in d["templating"]["list"]} == {"tf", "janela", "pais", "impacto", "dias"}


def _scoreboard():
    spec = importlib.util.spec_from_file_location("build_scoreboard", ROOT / "grafana" / "build_scoreboard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_committed_scoreboard_is_up_to_date():
    committed = (ROOT / "grafana" / "dashboards" / "placar-robo.json").read_text(encoding="utf-8")
    assert committed == _scoreboard().render(), "rode: python grafana/build_scoreboard.py"


@pytest.mark.integration
def test_scoreboard_queries_run(pg_conn):
    pg_conn.execute(
        "INSERT INTO bot_orders (id, strategy, root, side, volume, sl_points, position_id)"
        " VALUES ('a', 'bitcoin', 'WIN', 'buy', 1, 200, 7)"
    )
    pg_conn.execute(
        "INSERT INTO bot_deals VALUES (1, 7, now(), 'WING27', 'buy', 'in', 1, 100, 0, -1),"
        " (2, 7, now(), 'WING27', 'sell', 'out', 1, 200, 20, -1)"
    )
    results = {}
    for p in _scoreboard().build()["panels"]:
        sql = re.sub(r"\$__timeFilter\((\w+)\)", r"\1 > now() - INTERVAL '1 day'", p["targets"][0]["rawSql"])
        assert "$__" not in sql
        results[p["title"]] = pg_conn.execute(sql).fetchall()
    assert results["Resultado hoje"] == [(18.0,)]
    assert results["Demo: resultado acumulado por estratégia"][0][1:] == ("bitcoin WIN", 18.0)


def test_dashboards_live_outside_the_data_volume():
    """O volume grafana-data cobre /var/lib/grafana: um painel ali só chega na 1ª instalação."""
    for f in ("grafana/Dockerfile", "grafana/provisioning/dashboards/trbot.yaml", "docker-compose.yml"):
        text = (ROOT / f).read_text(encoding="utf-8")
        assert "/etc/grafana/dashboards" in text and "/var/lib/grafana/dashboards" not in text, f
