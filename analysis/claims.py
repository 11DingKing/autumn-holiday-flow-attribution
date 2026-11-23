"""联报引用核对:口径值计算、可比范围、交叉冲突与已发复核。

* net 引用:来源在主窗口(公告区间)加两侧肩部的全去向净增,单位为
  家庭出游次数。它是来源级口径,同一来源的净增只能被引用一次。
* receiving 引用:当地占用量变化,单位为出票房间数,按引用登记的
  日期区间计算,并给出肩部与全去向抵消检查。
* 候选出游按"恰好归属一个候选来源"枚举归属,所有合理归并与
  strict/loose 口径共同给出取值范围;申报值落在范围外即须修订。
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from . import core

TOLERANCE = 1.0  # 申报值与口径值的可接受绝对差

VERDICT_CONSISTENT = "consistent"    # 可引用
VERDICT_REVISE = "revise"            # 须修订
VERDICT_DESCRIPTIVE = "descriptive"  # 仅可引用描述性结论

VERDICT_LABELS = {VERDICT_CONSISTENT: "可引用",
                  VERDICT_REVISE: "须修订",
                  VERDICT_DESCRIPTIVE: "仅描述性"}


@dataclass
class ClaimAssessment:
    claim: object
    unit: str
    value_range: tuple               # (下界, 上界),跨全部合理归并
    scenario_ranges: dict            # scenario -> (下界, 上界)
    support: tuple                   # 可比性说明
    verdict: str
    reasons: tuple
    offsets: tuple = ()              # 抵消与旺日说明(receiving)
    conflicts: tuple = ()            # 与其他引用的交叉
    audit: dict | None = None        # issued 引用的复核结论


def _assignments(candidate_outings):
    """候选出游的归属枚举:每个出游恰好归属其一个候选来源。

    返回 [ {outing_key: source} ],outing_key 用首段 trip_id 标识。
    """
    if not candidate_outings:
        return [{}]
    keys = [o.legs[0].trip_id for o in candidate_outings]
    options = []
    for o in candidate_outings:
        sources = sorted({c.split(":")[0] for c in o.candidates})
        options.append(sources or [""])
    return [dict(zip(keys, combo)) for combo in itertools.product(*options)]


def _owned_outings(outings, source, assignment):
    owned = []
    for o in outings:
        if o.source == source:
            owned.append(o)
        elif not o.source and assignment.get(o.legs[0].trip_id) == source:
            owned.append(o)
    return owned


def _claim_span(claim, ctx):
    """net 口径的评估区间:各来源公告窗口加肩部的并集(裁剪到数据范围)。"""
    spans = []
    for source in claim.sources:
        scal = ctx.calendars.get((source, "P"))
        if scal and scal.full_span:
            spans.append(scal.full_span)
    if not spans:
        return None
    return (min(s[0] for s in spans), max(s[1] for s in spans))


def _support_notes(claim, ctx, span, destinations):
    """评估区间内的覆盖、路向与入账成熟度;返回 (说明列表, 可比日占比)。"""
    notes, total, comparable = [], 0, 0
    first, last = span
    last = min(last, ctx.dataset.data_end)
    for source in claim.sources:
        day = first
        while day <= last:
            total += 1
            if day + core.RECORD_LAG_DAYS * core.ONE_DAY > ctx.as_of:
                notes.append(f"{source} {day.isoformat()} 行程入账中,数值为暂估")
                day += core.ONE_DAY
                continue
            pooled = ctx.cells.pooled(source, day)
            if pooled == "complete":
                comparable += 1
            else:
                notes.append(f"{source} {day.isoformat()} 覆盖{pooled},该日不可比")
            day += core.ONE_DAY
        for dest in destinations:
            day = first
            while day <= last:
                mark = ctx.routes.get(source, dest, day)
                if mark is not None:
                    label = "路向关闭,该日剔除" if mark.pressure == "closed" \
                        else f"供给受限({mark.reason}),计入但不得作对照"
                    notes.append(f"{source}→{dest} {day.isoformat()} {label}")
                day += core.ONE_DAY
    ratio = (comparable / total) if total else 0.0
    return notes, ratio


def _net_value(claim, ctx, scenario, assignment):
    """来源主窗口加肩部的全去向净增(家庭出游次数)。"""
    total = 0.0
    unsupported = []
    for source in claim.sources:
        scal = ctx.calendars.get((source, "P"))
        if scal is None or scal.full_span is None:
            continue
        outings = _owned_outings(ctx.outings[scenario], source, assignment)
        decomp = core.decompose_source(
            source, outings, "outings", scal, ctx.cells, ctx.routes,
            ctx.dataset.data_start, ctx.dataset.data_end, as_of=ctx.as_of)
        total += decomp.net()
        unsupported.extend(decomp.unsupported)
    return total, tuple(sorted(set(unsupported)))


def _receiving_value(claim, ctx, scenario, assignment):
    """登记区间内 来源→接待地 的占用量(出票房间数)变化。"""
    total = 0.0
    stats = []
    unsupported = []
    for source in claim.sources:
        scal = ctx.calendars.get((source, "P"))
        if scal is None:
            continue
        outings = _owned_outings(ctx.outings[scenario], source, assignment)
        baseline = core.compute_baseline(
            source, outings, "rooms", scal, ctx.cells, ctx.routes,
            ctx.dataset.data_start, ctx.dataset.data_end, as_of=ctx.as_of)
        stat = core.span_stat(source, claim.destination, outings, "rooms",
                              baseline, ctx.cells, ctx.routes,
                              claim.first, claim.last, as_of=ctx.as_of)
        total += stat.delta
        stats.append((source, baseline, stat, outings))
        # 周末构成支撑:登记区间覆盖的星期几须各有至少2个参考日
        need = set()
        day = claim.first
        while day <= claim.last:
            need.add(day.weekday())
            day += core.ONE_DAY
        counts = baseline["counts"][claim.destination]
        if any(counts.get(w, 0) < 2 for w in need):
            unsupported.append(claim.destination)
    return (total, tuple(sorted(set(unsupported)))), stats


def _offset_notes(claim, ctx, scenario, assignment, stats):
    """肩部回落与其他去向下滑的抵消检查;旺日增量单列。"""
    notes = []
    for source, baseline, stat, outings in stats:
        front = core.span_stat(source, claim.destination, outings, "rooms",
                               baseline, ctx.cells, ctx.routes,
                               claim.first - 7 * core.ONE_DAY,
                               claim.first - core.ONE_DAY, as_of=ctx.as_of)
        back = core.span_stat(source, claim.destination, outings, "rooms",
                              baseline, ctx.cells, ctx.routes,
                              claim.last + core.ONE_DAY,
                              claim.last + 7 * core.ONE_DAY, as_of=ctx.as_of)
        shoulder = front.delta + back.delta
        if stat.delta > 0 and shoulder < -TOLERANCE:
            notes.append(
                f"{source}→{claim.destination} 窗口占用 +{stat.delta:.0f} 间,"
                f"前后肩部回落 {shoulder:.0f} 间,旺日增量被日期转移抵消")
        # 全去向口径:同一来源在窗口加肩部的房间净增
        scal = ctx.calendars.get((source, "P"))
        if scal and scal.full_span:
            decomp = core.decompose_source(
                source, outings, "rooms", scal, ctx.cells, ctx.routes,
                ctx.dataset.data_start, ctx.dataset.data_end, as_of=ctx.as_of)
            net_rooms = decomp.net()
            if stat.delta > 0 and net_rooms < stat.delta - TOLERANCE:
                notes.append(
                    f"{source} 全去向房间净增 {net_rooms:+.0f} 间,小于当地增量 "
                    f"{stat.delta:.0f} 间:当地变化含目的地重新分布,"
                    f"不能单独作为联盟新增客流发布")
        # 旺日
        peak = _peak_day(source, claim.destination, outings, baseline,
                         ctx, claim.first, claim.last)
        if peak:
            day, value = peak
            notes.append(f"{source}→{claim.destination} 旺日 {day.isoformat()} "
                         f"超出基线 {value:+.0f} 间")
    return notes


def _peak_day(source, dest, outings, baseline, ctx, first, last):
    daily = {}
    for o in outings:
        if o.traveled and o.destination == dest and first <= o.departure <= last:
            daily[o.departure] = daily.get(o.departure, 0) + o.rooms
    best = None
    day = first
    while day <= last:
        if ctx.cells.pooled(source, day) == "complete" and \
                ctx.routes.get(source, dest, day) is None:
            delta = daily.get(day, 0) - baseline["rates"][dest].get(day.weekday(), 0.0)
            if best is None or delta > best[1]:
                best = (day, delta)
        day += core.ONE_DAY
    return best


def evaluate_claim(claim, ctx):
    """在某一截止上下文 ctx 下评估一条引用。"""
    scenario_ranges, all_values, support = {}, [], []
    if claim.claim_type == "net":
        unit = "outings"
        span = _claim_span(claim, ctx)
        destinations = core.DESTINATIONS
    else:
        unit = "rooms"
        span = (claim.first, claim.last)
        destinations = (claim.destination,)

    if span is None:
        return ClaimAssessment(
            claim=claim, unit=unit, value_range=(0.0, 0.0), scenario_ranges={},
            support=("涉及来源均无公告假期窗口,net 口径不适用",),
            verdict=VERDICT_DESCRIPTIVE,
            reasons=("无公告假期,无法定义主窗口加肩部",))

    notes, ratio = _support_notes(claim, ctx, span, destinations)
    support.extend(notes)

    offsets = []
    unsupported = set()
    for scenario in core.SCENARIOS:
        values = []
        for assignment in _assignments(ctx.candidate_outings[scenario]):
            if claim.claim_type == "net":
                value, uns = _net_value(claim, ctx, scenario, assignment)
                values.append(value)
                unsupported.update(uns)
            else:
                (value, uns), stats = _receiving_value(claim, ctx, scenario,
                                                       assignment)
                values.append(value)
                unsupported.update(uns)
                if scenario == "loose" and not offsets:
                    offsets = _offset_notes(claim, ctx, scenario, assignment, stats)
        scenario_ranges[scenario] = (min(values), max(values))
        all_values.extend(values)

    lo, hi = min(all_values), max(all_values)

    reasons = []
    if unsupported:
        support.append("以下去向周末构成支撑不足:"
                       + "、".join(sorted(unsupported)))
    if ratio < 0.75:
        verdict = VERDICT_DESCRIPTIVE
        reasons.append(f"评估区间内可比日占比仅 {ratio:.0%},支撑断裂,"
                       f"只能给出描述性结论")
    elif unsupported:
        verdict = VERDICT_DESCRIPTIVE
        reasons.append("参考日周末构成支撑不足,只能给出描述性结论")
    elif lo - TOLERANCE <= claim.reported_count <= hi + TOLERANCE:
        verdict = VERDICT_CONSISTENT
        reasons.append(f"申报值 {claim.reported_count} 落在口径范围 "
                       f"[{lo:.1f}, {hi:.1f}] 内")
    else:
        verdict = VERDICT_REVISE
        reasons.append(f"申报值 {claim.reported_count} 超出口径范围 "
                       f"[{lo:.1f}, {hi:.1f}]")
    if claim.claim_type == "net":
        for source in claim.sources:
            scal = ctx.calendars.get((source, "P"))
            if scal and scal.announced:
                ann = scal.announced
                if not (claim.first <= ann[0] and ann[1] <= claim.last):
                    support.append(
                        f"{source} 公告窗口 {ann[0].isoformat()}..{ann[1].isoformat()} "
                        f"与登记区间 {claim.first.isoformat()}..{claim.last.isoformat()} "
                        f"不一致,按公告窗口加肩部计算")
    return ClaimAssessment(
        claim=claim, unit=unit, value_range=(lo, hi),
        scenario_ranges=scenario_ranges, support=tuple(support),
        verdict=verdict, reasons=tuple(reasons), offsets=tuple(offsets))


def detect_conflicts(claims, ctx):
    """交叉检查:同一来源的净增不得被多处各自引用。"""
    conflicts = {c.claim_id: [] for c in claims}
    nets = [c for c in claims if c.claim_type == "net"]
    for i, a in enumerate(nets):
        span_a = _claim_span(a, ctx)
        for b in nets[i + 1:]:
            shared = sorted(set(a.sources) & set(b.sources))
            if not shared:
                continue
            span_b = _claim_span(b, ctx)
            if span_a and span_b and span_a[0] <= span_b[1] and span_b[0] <= span_a[1]:
                text = (f"与 {b.claim_id} 同引来源 {'/'.join(shared)} 的全去向净增;"
                        f"同一部分净增只能使用一次,须按共同可比范围划分")
                conflicts[a.claim_id].append(text)
                conflicts[b.claim_id].append(text.replace(b.claim_id, a.claim_id, 1))
    # net 与 receiving 同范围:口径不同,不可互换
    for i, a in enumerate(claims):
        for b in claims[i + 1:]:
            if a.claim_type != b.claim_type and \
                    set(a.sources) & set(b.sources) and \
                    a.first <= b.last and b.first <= a.last:
                conflicts[a.claim_id].append(
                    f"与 {b.claim_id} 范围相交但口径不同"
                    f"({a.claim_type}/{b.claim_type}),不可互换引用")
                conflicts[b.claim_id].append(
                    f"与 {a.claim_id} 范围相交但口径不同"
                    f"({b.claim_type}/{a.claim_type}),不可互换引用")
    return conflicts


def audit_issued(claim, ctx_now, get_context):
    """已发(issued)引用复核:按发出日可见材料重算,对照当前结论。

    返回 dict:发出时取值范围、当前范围、依据材料(校历版本、凭证与
    行程可见量)、结论(仍成立/须修订/仅描述性)。
    """
    if claim.status != "issued" or claim.issued_at is None:
        return None
    ctx_then = get_context(claim.issued_at)
    then = evaluate_claim(claim, ctx_then)
    now = evaluate_claim(claim, ctx_now)

    def versions(ctx):
        return {f"{s}:P": ctx.calendars[(s, "P")].row.calendar_id
                for s in claim.sources if (s, "P") in ctx.calendars
                and ctx.calendars[(s, "P")].row}

    basis_then = {
        "as_of": claim.issued_at.isoformat(),
        "calendars": versions(ctx_then),
        "links_visible": ctx_then.visible_links,
        "trips_visible": ctx_then.visible_trips,
        "value_range": then.value_range,
        "verdict": then.verdict,
    }
    basis_now = {
        "as_of": ctx_now.as_of.isoformat(),
        "calendars": versions(ctx_now),
        "links_visible": ctx_now.visible_links,
        "trips_visible": ctx_now.visible_trips,
        "value_range": now.value_range,
        "verdict": now.verdict,
    }
    if then.verdict == VERDICT_CONSISTENT and now.verdict == VERDICT_CONSISTENT:
        outcome = "仍成立"
    elif now.verdict == VERDICT_DESCRIPTIVE:
        outcome = "仅可引用描述性结论"
    else:
        outcome = "须修订"
    changed = []
    if basis_then["calendars"] != basis_now["calendars"]:
        fmt = lambda d: "、".join(f"{k}={v}" for k, v in d.items())
        changed.append(f"校历版本变化: {fmt(basis_then['calendars'])} → "
                       f"{fmt(basis_now['calendars'])}")
    if basis_then["links_visible"] != basis_now["links_visible"]:
        fmt = lambda d: "、".join(f"{k} {v} 条" for k, v in d.items())
        changed.append(f"可见接续凭证变化: {fmt(basis_then['links_visible'])} → "
                       f"{fmt(basis_now['links_visible'])}")
    return {"claim_id": claim.claim_id, "outcome": outcome,
            "basis_then": basis_then, "basis_now": basis_now,
            "material_changes": changed}
