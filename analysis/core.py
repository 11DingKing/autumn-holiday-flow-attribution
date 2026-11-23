"""口径构建:校历暴露、出游归并、可比单元、基线与分解、对照路向。

业务规则(与 data-contract.md 对应):

* 校历:某地某年级仅采用截止时可见的最大版本;例外日优先于区间,
  class 从假期集中剔除,holiday 加入。假期暴露按家庭在来源地实际可用
  的校历判断。
* 出游:equivalent 凭证确认同一次出行,两种口径都归并;possible 仅在
  loose 口径归并。归并后一户出游计一次,出票房间数与入场人次仍按
  已完成行程各自求和,三种单位分别对回。
* 候选:来源/年级只能圈定候选时,该出游计入联盟总量一次;对任一候选
  来源给出 [不含, 含] 的界限,不在每处各计一次。
* 覆盖:某来源某日全部渠道 complete 才算完整可比单元;complete 且无
  出行才记零;partial/gap 日记缺失,不由其他渠道替补。
* 路向:closed 日该路向不可比,从实际与期望两侧同时剔除并给出可比
  子范围;binding 日记入但标注供给受限,且不得充当未受影响的对照。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from .model import ONE_DAY

SHOULDER_DAYS = 7
RECORD_LAG_DAYS = 3  # 行程记录滞后(由数据 observed max lag 确定),用于入账成熟度
DESTINATIONS = ("R1", "R2", "OUT", "UNKNOWN")
LOCAL_DESTINATIONS = ("R1", "R2")
UNITS = ("outings", "rooms", "entries")
UNIT_LABELS = {"outings": "家庭出游次数", "rooms": "出票房间数", "entries": "景点核销人次"}

HOLIDAY = "holiday"           # 实际假期日(区间减去返校例外、加上调休例外)
HOLE = "hole"                 # 公告区间内被返校例外剔除的日
FRONT = "shoulder_front"      # 前肩部:公告首日之前七天
BACK = "shoulder_back"        # 后肩部:公告末日之后七天
OUTSIDE = "outside"
SEGMENTS = (HOLIDAY, HOLE, FRONT, BACK)

SCENARIOS = ("strict", "loose")  # strict=仅 equivalent;loose=equivalent+possible


# ---------------------------------------------------------------- 校历

def effective_calendars(rows, as_of):
    """各 (source, grade) 取截止 as_of 可见(issued_at <= as_of)的最大版本。"""
    best = {}
    for row in rows:
        if row.issued_at and row.issued_at > as_of:
            continue
        key = (row.source, row.grade)
        if key not in best or row.version > best[key].version:
            best[key] = row
    return best


def holiday_days(row):
    """公告区间含首尾;class 例外剔除,holiday 例外补入。返回 date 集合。"""
    days = set()
    if row and row.first and row.last:
        day = row.first
        while day <= row.last:
            days.add(day)
            day += ONE_DAY
    if row and row.exception_day:
        if row.exception_type == "class":
            days.discard(row.exception_day)
        elif row.exception_type == "holiday":
            days.add(row.exception_day)
    return frozenset(days)


@dataclass(frozen=True)
class SourceCalendar:
    """某 (source, grade) 在截止日的有效校历及日分类。"""
    source: str
    grade: str
    row: object          # CalendarRow 或 None
    holidays: frozenset

    @property
    def announced(self):
        if self.row and self.row.first and self.row.last:
            return (self.row.first, self.row.last)
        return None

    @property
    def front_shoulder(self):
        if not self.announced:
            return None
        first = self.announced[0]
        return (first - SHOULDER_DAYS * ONE_DAY, first - ONE_DAY)

    @property
    def back_shoulder(self):
        if not self.announced:
            return None
        last = self.announced[1]
        return (last + ONE_DAY, last + SHOULDER_DAYS * ONE_DAY)

    @property
    def full_span(self):
        """主窗口加两侧肩部。"""
        if not self.announced:
            return None
        return (self.front_shoulder[0], self.back_shoulder[1])

    def classify(self, day):
        if day in self.holidays:
            return HOLIDAY
        ann = self.announced
        if ann and ann[0] <= day <= ann[1]:
            return HOLE
        front, back = self.front_shoulder, self.back_shoulder
        if front and front[0] <= day <= front[1]:
            return FRONT
        if back and back[0] <= day <= back[1]:
            return BACK
        return OUTSIDE


def build_source_calendars(dataset, as_of):
    """返回 {(source, grade): SourceCalendar}。"""
    effective = effective_calendars(dataset.calendars, as_of)
    return {
        key: SourceCalendar(source=key[0], grade=key[1], row=row,
                            holidays=holiday_days(row))
        for key, row in effective.items()
    }


# ---------------------------------------------------------------- 出游归并

@dataclass
class Outing:
    """一次家庭出游:由接续凭证归并的一组行程。"""
    legs: tuple            # Trip 元组(含取消段,取消段不计量)
    merged_by: tuple       # 参与归并的 link_id

    @property
    def completed(self):
        return [t for t in self.legs if t.state == "completed"]

    @property
    def traveled(self):
        return bool(self.completed)

    @property
    def representative(self):
        """代表行程:已完成段中出发最早者,决定出游的出发日与去向。"""
        done = self.completed
        if not done:
            return None
        return min(done, key=lambda t: (t.departure, t.trip_id))

    @property
    def rooms(self):
        return sum(t.rooms for t in self.completed)

    @property
    def entries(self):
        return sum(t.entries for t in self.completed)

    @property
    def source(self):
        for t in self.legs:
            if t.source:
                return t.source
        return ""

    @property
    def grade(self):
        for t in self.legs:
            if t.grade:
                return t.grade
        return ""

    @property
    def candidates(self):
        """无确定来源时,各行程候选的并集。"""
        found = []
        for t in self.legs:
            for c in t.candidates:
                if c not in found:
                    found.append(c)
        return tuple(found)

    @property
    def departure(self):
        rep = self.representative
        return rep.departure if rep else None

    @property
    def destination(self):
        rep = self.representative
        return rep.destination if rep else None


def build_outings(dataset, as_of, scenario):
    """按截止可见的行程与凭证归并出游。

    scenario='strict' 仅归并 equivalent;'loose' 同时归并 possible。
    返回 (outings, 可见行程数, 可见凭证数)。
    """
    trips = [t for t in dataset.trips if t.recorded_at and t.recorded_at <= as_of]
    by_id = {t.trip_id: t for t in trips}
    links = [l for l in dataset.links
             if l.recorded_at and l.recorded_at <= as_of
             and (l.relation == "equivalent" or scenario == "loose")
             and l.earlier in by_id and l.later in by_id]

    parent = {t.trip_id: t.trip_id for t in trips}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    link_used = {}
    for l in links:
        union(l.earlier, l.later)
        link_used.setdefault(frozenset((l.earlier, l.later)), l.link_id)

    groups = {}
    for t in trips:
        groups.setdefault(find(t.trip_id), []).append(t)

    outings = []
    for members in groups.values():
        ids = {t.trip_id for t in members}
        used = tuple(sorted(lid for (a, b), lid in link_used.items()
                            if a in ids and b in ids))
        legs = tuple(sorted(members, key=lambda t: (t.departure, t.trip_id)))
        outings.append(Outing(legs=legs, merged_by=used))
    outings.sort(key=lambda o: (o.legs[0].departure, o.legs[0].trip_id))
    return outings, len(trips), len(links)


# ---------------------------------------------------------------- 可比单元

class CellIndex:
    """(source, day) 的合并观测状态。"""

    def __init__(self, dataset):
        self.channels = dataset.channels
        self.by_source_day = {}
        for c in dataset.coverage:
            self.by_source_day.setdefault((c.source, c.departure), {})[c.channel] = c.status

    def pooled(self, source, day):
        """complete=全渠道完整;gap=无任何完整观测;partial=介于其间。"""
        states = self.by_source_day.get((source, day))
        if not states:
            return "gap"
        values = set(states.values())
        if values == {"complete"}:
            return "complete"
        if "complete" not in values and "partial" not in values:
            return "gap"
        return "partial"

    def comparable_ranges(self, source, start, end):
        """连续 complete 的可比子范围列表 [(首, 尾)]。"""
        ranges, run_start = [], None
        day = start
        while day <= end:
            if self.pooled(source, day) == "complete":
                run_start = run_start or day
            else:
                if run_start is not None:
                    ranges.append((run_start, day - ONE_DAY))
                    run_start = None
            day += ONE_DAY
        if run_start is not None:
            ranges.append((run_start, end))
        return ranges


class RouteIndex:
    def __init__(self, dataset):
        self.pressure = {(r.source, r.destination, r.departure): r
                         for r in dataset.route_status}

    def get(self, source, destination, day):
        return self.pressure.get((source, destination, day))


# ---------------------------------------------------------------- 基线与分解

def _extractor(unit):
    if unit == "outings":
        return lambda o: 1
    if unit == "rooms":
        return lambda o: o.rooms
    return lambda o: o.entries


@dataclass
class SegmentStat:
    actual: float = 0.0
    expected: float = 0.0
    days: int = 0                     # 纳入比较的可比日数
    dropped: tuple = ()               # (日期, 原因) 被剔除的日
    binding_days: tuple = ()          # 供给受限但仍计入的日

    @property
    def delta(self):
        return self.actual - self.expected


@dataclass
class DestDecomp:
    destination: str
    segments: dict                    # segment -> SegmentStat

    def window_delta(self):
        return sum(self.segments[s].delta for s in (HOLIDAY, HOLE))

    def shoulder_delta(self):
        return sum(self.segments[s].delta for s in (FRONT, BACK))

    def total_delta(self):
        return self.window_delta() + self.shoulder_delta()


@dataclass
class SourceDecomp:
    source: str
    unit: str
    by_dest: dict                     # destination -> DestDecomp
    baseline: dict                    # 诊断信息
    notes: tuple = ()
    unsupported: tuple = ()           # 周末构成支撑不足的去向

    def net(self):
        """主窗口加肩部的全去向净增。"""
        return sum(d.total_delta() for d in self.by_dest.values())

    def gross_gain(self):
        return sum(max(d.total_delta(), 0.0) for d in self.by_dest.values())

    def gross_loss(self):
        return sum(min(d.total_delta(), 0.0) for d in self.by_dest.values())

    def redistribution(self):
        """被其他去向下滑抵消的部分(目的地重新分布)。"""
        return min(self.gross_gain(), -self.gross_loss())

    def date_shift(self):
        """窗口内增量中被肩部回落解释的部分(日期转移)。"""
        win = sum(d.window_delta() for d in self.by_dest.values())
        sho = sum(d.shoulder_delta() for d in self.by_dest.values())
        if win > 0 and sho < 0:
            return min(win, -sho)
        return 0.0


def _weekday_rates(daily_values):
    """{weekday: [values]} -> {weekday: mean} 与样本数。"""
    rates, counts = {}, {}
    for weekday, values in daily_values.items():
        rates[weekday] = sum(values) / len(values)
        counts[weekday] = len(values)
    return rates, counts


def _daily_values(source, outings, unit, start, end):
    extract = _extractor(unit)
    daily = {}
    for o in outings:
        if not o.traveled or o.departure is None:
            continue
        if not (start <= o.departure <= end):
            continue
        key = (o.destination, o.departure)
        daily[key] = daily.get(key, 0.0) + extract(o)
    return daily


def compute_baseline(source, outings, unit, scal, cells, routes, start, end,
                     as_of=None):
    """参考日基线:分类 outside、合并覆盖 complete、路向无 closed/binding、
    且行程已成熟(记录滞后内)的日,按星期几取均值,保证周末构成可比。
    未成熟日的"无出行"不是确认的零,不得进入基线。"""
    daily = _daily_values(source, outings, unit, start, end)
    ref_values = {d: {} for d in DESTINATIONS}   # dest -> weekday -> [values]
    ref_pre, ref_post = {d: [] for d in DESTINATIONS}, {d: [] for d in DESTINATIONS}
    span = scal.full_span
    weekend_trips = {d: [0.0, 0.0] for d in DESTINATIONS}
    day = start
    while day <= end:
        mature = as_of is None or day + RECORD_LAG_DAYS * ONE_DAY <= as_of
        if mature and scal.classify(day) == OUTSIDE \
                and cells.pooled(source, day) == "complete":
            for dest in DESTINATIONS:
                mark = routes.get(source, dest, day)
                if mark is not None:  # closed/binding 日均不作常态参考
                    continue
                value = daily.get((dest, day), 0.0)
                ref_values[dest].setdefault(day.weekday(), []).append(value)
                half = ref_pre if (span and day < span[0]) else ref_post
                half[dest].append((day, value))
                if day.weekday() >= 5:
                    weekend_trips[dest][0] += value
                weekend_trips[dest][1] += value
        day += ONE_DAY

    rates, counts, pre_mean, post_mean, weekend_share, mean_daily = {}, {}, {}, {}, {}, {}
    for dest in DESTINATIONS:
        rates[dest], counts[dest] = _weekday_rates(ref_values[dest])
        pre_mean[dest] = _matched_weekday_mean(ref_pre[dest])
        post_mean[dest] = _matched_weekday_mean(ref_post[dest])
        tot = weekend_trips[dest][1]
        weekend_share[dest] = (weekend_trips[dest][0] / tot) if tot else 0.0
        all_values = [v for values in ref_values[dest].values() for v in values]
        mean_daily[dest] = (sum(all_values) / len(all_values)) if all_values else 0.0

    return {
        "rates": rates, "counts": counts, "pre_mean": pre_mean,
        "post_mean": post_mean, "weekend_share": weekend_share,
        "mean_daily": mean_daily,
    }


def span_stat(source, dest, outings, unit, baseline, cells, routes, first, last,
              as_of=None):
    """任意区间 [first, last] 的实际/期望(仅可比日),供引用核对使用。"""
    daily = _daily_values(source, outings, unit, first, last)
    stat = SegmentStat()
    counts = baseline["counts"][dest]
    day = first
    while day <= last:
        if as_of is not None and day + RECORD_LAG_DAYS * ONE_DAY > as_of:
            stat.dropped += ((day, "行程入账中"),)
            day += ONE_DAY
            continue
        pooled = cells.pooled(source, day)
        mark = routes.get(source, dest, day)
        if pooled != "complete":
            stat.dropped += ((day, f"覆盖{pooled}"),)
        elif mark is not None and mark.pressure == "closed":
            stat.dropped += ((day, "路向关闭"),)
        elif counts.get(day.weekday(), 0) < 2:
            stat.dropped += ((day, "该星期几参考不足"),)
        else:
            stat.days += 1
            stat.actual += daily.get((dest, day), 0.0)
            stat.expected += baseline["rates"][dest].get(day.weekday(), 0.0)
            if mark is not None and mark.pressure == "binding":
                stat.binding_days += ((day, mark.reason),)
        day += ONE_DAY
    return stat


def decompose_source(source, outings, unit, scal, cells, routes, start, end,
                     as_of=None):
    """对某来源在 [start, end] 内按 实际假期/空洞/前后肩部 分解某单位。

    outings: 已归属到该来源的出游(候选归属由调用方决定)。
    as_of: 截止日;未成熟(入账中)的日从实际与期望两侧剔除。
    """
    daily = _daily_values(source, outings, unit, start, end)
    baseline = compute_baseline(source, outings, unit, scal, cells, routes,
                                start, end, as_of=as_of)
    rates, counts = baseline["rates"], baseline["counts"]
    pre_mean, post_mean = baseline["pre_mean"], baseline["post_mean"]
    span = scal.full_span

    # ---- 分段实际与期望 ----
    seg_days = {s: [] for s in SEGMENTS}
    day = start
    while day <= end:
        cls = scal.classify(day)
        if cls in seg_days:
            seg_days[cls].append(day)
        day += ONE_DAY

    by_dest, notes = {}, []
    for dest in DESTINATIONS:
        supported = {w for w in range(7) if counts[dest].get(w, 0) >= 2}
        segments = {}
        for seg in SEGMENTS:
            stat = SegmentStat()
            for day in seg_days[seg]:
                if as_of is not None \
                        and day + RECORD_LAG_DAYS * ONE_DAY > as_of:
                    stat.dropped += ((day, "行程入账中"),)
                    continue
                pooled = cells.pooled(source, day)
                mark = routes.get(source, dest, day)
                if pooled != "complete":
                    stat.dropped += ((day, f"覆盖{pooled}"),)
                    continue
                if mark is not None and mark.pressure == "closed":
                    stat.dropped += ((day, "路向关闭"),)
                    continue
                if day.weekday() not in supported:
                    stat.dropped += ((day, "该星期几参考不足"),)
                    continue
                stat.days += 1
                stat.actual += daily.get((dest, day), 0.0)
                stat.expected += rates[dest].get(day.weekday(), 0.0)
                if mark is not None and mark.pressure == "binding":
                    stat.binding_days += ((day, mark.reason),)
            segments[seg] = stat
        by_dest[dest] = DestDecomp(destination=dest, segments=segments)

    # ---- 支撑说明 ----
    unsupported = []
    for dest in DESTINATIONS:
        need = {d.weekday() for s in SEGMENTS for d in seg_days[s]}
        missing = sorted(w for w in need if counts[dest].get(w, 0) < 2)
        if missing:
            unsupported.append(dest)
            names = "一二三四五六日"
            notes.append(
                f"{dest}: 参考日中星期{'、星期'.join(names[w] for w in missing)}"
                f"样本不足2天,周末构成支撑不足,结果仅作描述")
        pre, post = pre_mean[dest], post_mean[dest]
        if pre and post and abs(post - pre) / pre > 0.25:
            notes.append(
                f"{dest}: 节前段日均 {pre:.1f} 与节后段日均 {post:.1f} 相差超过25%,"
                f"节前走势不稳,结果仅作描述")
    if span and span[1] > end:
        notes.append(f"后肩部 {(end + ONE_DAY).isoformat()} 起超出数据范围,肩部被截断")

    return SourceDecomp(source=source, unit=unit, by_dest=by_dest,
                        baseline=baseline, notes=tuple(notes),
                        unsupported=tuple(unsupported))


def _matched_weekday_mean(day_values):
    if not day_values:
        return 0.0
    by_weekday = {}
    for day, value in day_values:
        by_weekday.setdefault(day.weekday(), []).append(value)
    means = [sum(v) / len(v) for v in by_weekday.values()]
    return sum(means) / len(means) if means else 0.0


# ---------------------------------------------------------------- 对照路向

@dataclass
class ControlAssessment:
    source: str
    destination: str
    control_source: str
    valid: bool
    reasons: tuple
    control_delta: float | None   # 对照路向在同一批假期日上的净变化


def assess_controls(source, dest, source_scals, outings_by_source, cells,
                    routes, start, end, window_days):
    """为 (source, dest) 寻找未受影响的对照来源,逐项给出可比支撑结论。

    window_days: 本来源公告窗口内的日期(含返校空洞日)。接待地在这些
    日期受其他在假来源挤占(binding)的路向不得作为未受影响的对照。
    """
    results = []
    span_days = sorted(window_days)
    for other in sorted(source_scals):
        if other == source:
            continue
        oscal = source_scals[other]
        reasons = []
        # 同期在假:对照来源的窗口加肩部不得与本来源实际假期日相交
        ospan = oscal.full_span
        if ospan and span_days and not (ospan[1] < span_days[0] or ospan[0] > span_days[-1]):
            results.append(ControlAssessment(source, dest, other, False,
                                             ("同期在假或肩部相交",), None))
            continue
        # 观测覆盖:本来源实际假期日上对照来源须逐日 complete
        if any(cells.pooled(other, d) != "complete" for d in span_days):
            reasons.append("假期日观测不完整")
        # 交通可达/接待:对照路向在假期日不得 closed 或 binding
        marks = [routes.get(other, dest, d) for d in span_days]
        if any(m is not None for m in marks):
            hit = next(m for m in marks if m is not None)
            reasons.append(f"路向{hit.pressure}({hit.reason}),不能作为未受影响对照")
        # 量级可比:对照来源日均出游应在 [0.5, 2] 倍内
        own = _mean_daily_to(outings_by_source.get(source, ()), dest)
        ctl = _mean_daily_to(outings_by_source.get(other, ()), dest)
        if own > 0 and not (0.5 <= ctl / own <= 2.0):
            reasons.append(f"日均量级不可比(自身{own:.1f},对照{ctl:.1f})")
        # 周末构成:周末出发占比相差不超过15个百分点
        ws_own = _weekend_share(outings_by_source.get(source, ()), dest)
        ws_ctl = _weekend_share(outings_by_source.get(other, ()), dest)
        if abs(ws_own - ws_ctl) > 0.15:
            reasons.append(f"周末构成差异 {abs(ws_own - ws_ctl):.0%} 超过15个百分点")
        # 节前走势:对照路向节前段与节后段 weekday 匹配均值相差不超过25%
        pre, post = _pre_post_means(outings_by_source.get(other, ()), dest, span_days)
        if pre and post and abs(post - pre) / pre > 0.25:
            reasons.append(f"对照路向节前走势不稳(节前{pre:.1f}/节后{post:.1f})")
        delta = None
        if not reasons:
            delta = _delta_on_days(outings_by_source.get(other, ()), dest,
                                   span_days, start, end)
        results.append(ControlAssessment(source, dest, other, not reasons,
                                         tuple(reasons), delta))
    return results


def _mean_daily_to(outings, dest):
    days = {}
    for o in outings:
        if o.traveled and o.destination == dest:
            days[o.departure] = days.get(o.departure, 0) + 1
    return sum(days.values()) / max(len({o.departure for o in outings if o.traveled}), 1)


def _weekend_share(outings, dest):
    values = [o for o in outings if o.traveled and o.destination == dest]
    if not values:
        return 0.0
    return sum(1 for o in values if o.departure.weekday() >= 5) / len(values)


def _pre_post_means(outings, dest, span_days):
    if not span_days:
        return 0.0, 0.0
    first = span_days[0]
    pre, post = {}, {}
    for o in outings:
        if not (o.traveled and o.destination == dest):
            continue
        target = pre if o.departure < first else post
        target.setdefault(o.departure.weekday(), []).append(1)
    def mean(d):
        return sum(sum(v) / len(v) for v in d.values()) / max(len(d), 1) if d else 0.0
    return mean(pre), mean(post)


def _delta_on_days(outings, dest, days, start, end):
    """对照路向在给定假期日上的实际与(自身参考日 weekday 均值)期望之差。"""
    day_set = set(days)
    ref = {}
    for o in outings:
        if not o.traveled:
            continue
        if o.departure in day_set:
            continue
        ref.setdefault((o.destination, o.departure.weekday()), []).append(1)
    actual = sum(1 for o in outings
                 if o.traveled and o.destination == dest and o.departure in day_set)
    expected = 0.0
    for d in day_set:
        values = ref.get((dest, d.weekday()))
        if values:
            expected += sum(values) / len(values)
    return actual - expected


def immature_days(scal, as_of, start, end):
    """窗口加肩部内、出发行程可能尚未完全入账(记录滞后)的日期。"""
    days = []
    if scal is None or scal.full_span is None:
        return days
    day = max(scal.full_span[0], start)
    last = min(scal.full_span[1], end)
    while day <= last:
        if day + RECORD_LAG_DAYS * ONE_DAY > as_of:
            days.append(day)
        day += ONE_DAY
    return days


# ---------------------------------------------------------------- 汇总上下文

@dataclass
class Context:
    """一次截止(as_of)下的全部口径结果。"""
    dataset: object
    as_of: dt.date
    calendars: dict          # (source, grade) -> SourceCalendar
    cells: CellIndex
    routes: RouteIndex
    outings: dict            # scenario -> [Outing]
    visible_trips: dict      # scenario -> int
    visible_links: dict      # scenario -> int
    candidate_outings: dict  # scenario -> [Outing](来源仅为候选)
    decomps: dict            # (scenario, bound, source, unit) -> SourceDecomp
    controls: tuple
    notes: tuple = ()


def _outing_belongs(outing, source, bound):
    """bound='low' 仅确定来源;'high' 另计入列该来源为候选的出游。"""
    if outing.source == source:
        return True
    if bound == "high" and not outing.source:
        return any(c.split(":")[0] == source for c in outing.candidates)
    return False


def build_context(dataset, as_of, sources=None, units=UNITS):
    calendars = build_source_calendars(dataset, as_of)
    cells = CellIndex(dataset)
    routes = RouteIndex(dataset)
    sources = sources or dataset.sources

    outings_by_scenario, visible_trips, visible_links = {}, {}, {}
    candidates = {}
    for scenario in SCENARIOS:
        outings, n_trips, n_links = build_outings(dataset, as_of, scenario)
        outings_by_scenario[scenario] = outings
        visible_trips[scenario] = n_trips
        visible_links[scenario] = n_links
        candidates[scenario] = [o for o in outings if not o.source and o.candidates]

    decomps = {}
    for scenario in SCENARIOS:
        outings = outings_by_scenario[scenario]
        for source in sources:
            scal = calendars.get((source, "P"))
            if scal is None:
                continue
            for bound in ("low", "high"):
                owned = [o for o in outings if _outing_belongs(o, source, bound)]
                for unit in units:
                    decomps[(scenario, bound, source, unit)] = decompose_source(
                        source, owned, unit, scal, cells, routes,
                        dataset.data_start, dataset.data_end, as_of=as_of)

    # 对照评估基于 strict+low 口径的确定出游;路向与覆盖检查按公告窗口日
    controls = []
    certain = {s: [o for o in outings_by_scenario["strict"]
                   if _outing_belongs(o, s, "low")] for s in sources}
    scal_p = {s: calendars.get((s, "P")) for s in sources}
    for source in sources:
        scal = scal_p[source]
        if scal is None or not scal.announced:
            continue
        window_days = []
        day = scal.announced[0]
        while day <= scal.announced[1]:
            window_days.append(day)
            day += ONE_DAY
        for dest in DESTINATIONS:
            controls.extend(assess_controls(
                source, dest, scal_p, certain, cells, routes,
                dataset.data_start, dataset.data_end, window_days))

    return Context(dataset=dataset, as_of=as_of, calendars=calendars,
                   cells=cells, routes=routes, outings=outings_by_scenario,
                   visible_trips=visible_trips, visible_links=visible_links,
                   candidate_outings=candidates, decomps=decomps,
                   controls=tuple(controls))
