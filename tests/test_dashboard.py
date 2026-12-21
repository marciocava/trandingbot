import importlib.util
import json
from pathlib import Path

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
