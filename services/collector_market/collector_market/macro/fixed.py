"""Eventos de data fixa lidos de config/calendar.yaml (Copom, FOMC...)."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .models import EconEvent


def load(path: str | Path) -> list[EconEvent]:
    p = Path(path)
    if not p.exists():
        return []
    raw = yaml.safe_load(p.read_text()) or {}
    out = []
    for group in raw.get("groups", []):
        tz = ZoneInfo(group["timezone"])
        hh, mm = (int(x) for x in str(group["time"]).split(":"))
        for d in group.get("dates", []):
            day = d if not isinstance(d, str) else datetime.fromisoformat(d).date()
            ts = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            out.append(
                EconEvent(
                    source="fixed",
                    event_key=f"{group['key']}|{day.isoformat()}",
                    ts=ts,
                    country=group["country"],
                    title=group["title"],
                    impact=group.get("impact", "High"),
                )
            )
    return out
