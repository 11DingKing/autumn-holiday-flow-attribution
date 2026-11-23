"""数据装载与记录类型。

所有记录原样保留,可见性(截止日 as_of)在 core 中按字段过滤:
校历 issued_at、行程 recorded_at、接续凭证 recorded_at、引用 issued_at。
"""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass
from pathlib import Path

ONE_DAY = dt.timedelta(days=1)


def parse_date(text):
    text = (text or "").strip()
    return dt.date.fromisoformat(text) if text else None


@dataclass(frozen=True)
class Trip:
    trip_id: str
    household: str
    source: str            # 空串表示来源未定,见 candidates
    grade: str
    candidates: tuple      # 形如 ("A:P", "B:P") 的并列可能来源:年级
    channel: str
    departure: dt.date
    destination: str
    state: str             # completed / cancelled
    rooms: int
    entries: int
    recorded_at: dt.date


@dataclass(frozen=True)
class CalendarRow:
    calendar_id: str
    source: str
    grade: str
    first: dt.date | None
    last: dt.date | None
    exception_day: dt.date | None
    exception_type: str    # class=区间内返校 holiday=区间外调休
    issued_at: dt.date
    version: int


@dataclass(frozen=True)
class Link:
    link_id: str
    earlier: str
    later: str
    relation: str          # equivalent=确认同一次出行 possible=待核对
    recorded_at: dt.date


@dataclass(frozen=True)
class CoverageRow:
    channel: str
    source: str
    departure: dt.date
    status: str            # complete / partial / gap


@dataclass(frozen=True)
class RouteStatusRow:
    source: str
    destination: str
    departure: dt.date
    pressure: str          # binding=受其他在假来源挤占 closed=无法按常态接待
    reason: str


@dataclass(frozen=True)
class Claim:
    claim_id: str
    destination: str
    sources: tuple
    first: dt.date
    last: dt.date
    claim_type: str        # net=来源全去向净增 receiving=当地占用量变化
    reported_count: int
    status: str            # filed / issued
    issued_at: dt.date | None


@dataclass
class Dataset:
    trips: list
    calendars: list
    links: list
    coverage: list
    route_status: list
    claims: list
    data_dir: Path

    @property
    def channels(self):
        return sorted({c.channel for c in self.coverage})

    @property
    def sources(self):
        return sorted({c.source for c in self.coverage})

    @property
    def data_start(self):
        return min(c.departure for c in self.coverage)

    @property
    def data_end(self):
        return max(c.departure for c in self.coverage)


def _read(data_dir, name):
    with (Path(data_dir) / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def load(data_dir):
    """读取 data 目录下全部六张表,不做任何截止过滤。"""
    data_dir = Path(data_dir)
    trips = [
        Trip(
            trip_id=r["trip_id"], household=r["household"], source=r["source"],
            grade=r["grade"],
            candidates=tuple(x for x in r["candidates"].split("|") if x),
            channel=r["channel"], departure=parse_date(r["departure"]),
            destination=r["destination"], state=r["state"],
            rooms=int(r["rooms"]), entries=int(r["entries"]),
            recorded_at=parse_date(r["recorded_at"]),
        ) for r in _read(data_dir, "trips")
    ]
    calendars = [
        CalendarRow(
            calendar_id=r["calendar_id"], source=r["source"], grade=r["grade"],
            first=parse_date(r["first"]), last=parse_date(r["last"]),
            exception_day=parse_date(r["exception_day"]),
            exception_type=r["exception_type"], issued_at=parse_date(r["issued_at"]),
            version=int(r["version"]),
        ) for r in _read(data_dir, "calendars")
    ]
    links = [
        Link(link_id=r["link_id"], earlier=r["earlier"], later=r["later"],
             relation=r["relation"], recorded_at=parse_date(r["recorded_at"]))
        for r in _read(data_dir, "links")
    ]
    coverage = [
        CoverageRow(channel=r["channel"], source=r["source"],
                    departure=parse_date(r["departure"]), status=r["status"])
        for r in _read(data_dir, "coverage")
    ]
    route_status = [
        RouteStatusRow(source=r["source"], destination=r["destination"],
                       departure=parse_date(r["departure"]), pressure=r["pressure"],
                       reason=r["reason"])
        for r in _read(data_dir, "route_status")
    ]
    claims = [
        Claim(
            claim_id=r["claim_id"], destination=r["destination"],
            sources=tuple(x for x in r["sources"].split("|") if x),
            first=parse_date(r["first"]), last=parse_date(r["last"]),
            claim_type=r["claim_type"], reported_count=int(r["reported_count"]),
            status=r["status"], issued_at=parse_date(r["issued_at"]),
        ) for r in _read(data_dir, "claims")
    ]
    return Dataset(trips=trips, calendars=calendars, links=links,
                   coverage=coverage, route_status=route_status, claims=claims,
                   data_dir=data_dir)
