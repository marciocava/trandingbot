from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True, slots=True)
class EconEvent:
    source: str
    event_key: str
    ts: datetime  # com fuso
    country: str
    title: str
    impact: str = "Medium"
    forecast: str | None = None
    previous: str | None = None
    actual: str | None = None


@dataclass(frozen=True, slots=True)
class MacroPoint:
    series: str
    ts: datetime  # com fuso
    value: float
    tag: str = ""


@dataclass(frozen=True, slots=True)
class Expectation:
    indicator: str
    ref_month: date
    survey_date: date
    median: float
    mean: float | None = None
    respondents: int | None = None
