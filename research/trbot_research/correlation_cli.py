"""Roda o estudo de correlação no histórico do banco e grava um relatório markdown.

correlation-study --start 2025-01-01 --out research/output
"""

import argparse
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from trbot_core import db
from trbot_core.settings import get_settings

from .correlation import Pair, run_study

# (rótulo, fonte, símbolo, timeframe base)
SERIES = [
    ("WIN$", "mt5", "WIN$", "M1"),
    ("WDO$", "mt5", "WDO$", "M1"),
    ("NQ=F", "yahoo", "NQ=F", "M1"),
    ("BTCUSDT", "binance", "BTCUSDT", "M1"),
    ("DX-Y.NYB", "yahoo", "DX-Y.NYB", "M1"),
]
PAIRS = [Pair("WIN$", "NQ=F"), Pair("WIN$", "BTCUSDT"), Pair("WDO$", "DX-Y.NYB")]


def load_closes(conn, start: datetime, end: datetime, timeframe: str | None = None) -> pd.DataFrame:
    cols = {}
    for label, source, symbol, tf in SERIES:
        rows = conn.execute(
            "SELECT ts, close FROM candles WHERE source=%s AND symbol=%s AND timeframe=%s AND ts>=%s AND ts<%s"
            " ORDER BY ts",
            (source, symbol, timeframe or tf, start, end),
        ).fetchall()
        if rows:
            idx = pd.DatetimeIndex([r[0] for r in rows]).tz_convert(UTC)
            cols[label] = pd.Series([r[1] for r in rows], index=idx)
    conn.commit()
    return pd.DataFrame(cols)


def to_markdown(result: dict, start: datetime, end: datetime) -> str:
    lines = [
        "# Estudo de correlação",
        "",
        f"Período: {start:%Y-%m-%d} a {end:%Y-%m-%d} (UTC). Gerado em {datetime.now(UTC):%Y-%m-%d %H:%M} UTC.",
        "",
        "Lead-lag: `lag > 0` quer dizer que o ativo externo se move antes do brasileiro.",
        "",
    ]
    for (m, target, driver), t in result.items():
        lines += [f"## {target} x {driver}, retornos de {m} min", ""]
        lines += [
            "**Estabilidade mensal:** "
            + ", ".join(f"{k}={v:.3g}" if isinstance(v, float) else f"{k}={v}" for k, v in t["estabilidade"].items()),
            "",
        ]
        lines += ["### Por janela do pregão", "", t["janelas"].to_markdown(floatfmt=".3f"), ""]
        ll = t["lead_lag"]
        best = ll["corr"].abs().idxmax() if ll["corr"].notna().any() else None
        lines += [f"### Lead-lag (maior |corr| no lag {best})", "", ll.to_markdown(floatfmt=".3f"), ""]
        lines += ["### Por mês", "", t["mensal"].to_markdown(floatfmt=".3f"), ""]
    return "\n".join(lines)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="correlation-study")
    p.add_argument("--start", required=True)
    p.add_argument("--end")
    p.add_argument("--timeframe", help="força o mesmo timeframe para todas as séries (ex. M5)")
    p.add_argument("--minutes", default="1,5")
    p.add_argument("--out", default="research/output")
    args = p.parse_args(argv)

    start = datetime.fromisoformat(args.start).replace(tzinfo=UTC)
    end = datetime.fromisoformat(args.end).replace(tzinfo=UTC) if args.end else datetime.now(UTC)
    conn = db.connect(get_settings().database_url)
    closes = load_closes(conn, start, end, args.timeframe)
    result = run_study(closes, PAIRS, tuple(int(x) for x in args.minutes.split(",")))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = out / f"correlacao_{start:%Y%m%d}_{end:%Y%m%d}.md"
    report.write_text(to_markdown(result, start, end))
    print(report)


if __name__ == "__main__":
    main()
