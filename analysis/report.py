"""分析流水线与报告渲染。

analyze() 汇总全部口径结果为字典(可 JSON 序列化),
render_markdown() 生成面向旅游联合办公室的中文说明。
"""
from __future__ import annotations

import datetime as dt

from . import claims as claims_mod
from . import core

SEGMENT_LABELS = {core.HOLIDAY: "实际假期", core.HOLE: "区间内返校日",
                  core.FRONT: "前肩部", core.BACK: "后肩部"}
DEST_LABELS = {"R1": "本地R1", "R2": "本地R2", "OUT": "联盟外",
               "UNKNOWN": "未监测去向"}


# ---------------------------------------------------------------- 结果汇总

def _range_of(values):
    values = list(values)
    return (min(values), max(values)) if values else (0.0, 0.0)


def _decomp_summary(ctx, source):
    """某来源三种单位、两种归并口径与候选界限下的分解摘要。"""
    out = {"units": {}, "derived": {}}
    for unit in core.UNITS:
        combos = {}
        for scenario in core.SCENARIOS:
            for bound in ("low", "high"):
                combos[(scenario, bound)] = ctx.decomps[
                    (scenario, bound, source, unit)]
        dests = {}
        for dest in core.DESTINATIONS:
            dests[dest] = {
                "window": _range_of(c.by_dest[dest].window_delta()
                                    for c in combos.values()),
                "shoulder": _range_of(c.by_dest[dest].shoulder_delta()
                                      for c in combos.values()),
                "total": _range_of(c.by_dest[dest].total_delta()
                                   for c in combos.values()),
            }
        out["units"][unit] = {"destinations": dests}
    for scenario in core.SCENARIOS:
        lows = {u: ctx.decomps[(scenario, "low", source, u)] for u in core.UNITS}
        highs = {u: ctx.decomps[(scenario, "high", source, u)] for u in core.UNITS}
        out["derived"][scenario] = {
            "net": _range_of([lows["outings"].net(), highs["outings"].net()]),
            "date_shift": _range_of([lows["outings"].date_shift(),
                                     highs["outings"].date_shift()]),
            "redistribution": _range_of(
                [lows["outings"].redistribution(), highs["outings"].redistribution()]),
        }
    ref = ctx.decomps[("strict", "low", source, "outings")]
    out["notes"] = sorted({n for c in combos.values() for n in c.notes})
    out["baseline"] = {
        dest: {
            "mean_daily": ref.baseline["mean_daily"][dest],
            "weekend_share": ref.baseline["weekend_share"][dest],
            "pre_mean": ref.baseline["pre_mean"][dest],
            "post_mean": ref.baseline["post_mean"][dest],
        } for dest in core.DESTINATIONS
    }
    # 各去向分段明细(strict+low 口径,供报告表格)
    out["detail"] = {
        dest: {
            seg: {
                "actual": ref.by_dest[dest].segments[seg].actual,
                "expected": round(ref.by_dest[dest].segments[seg].expected, 2),
                "days": ref.by_dest[dest].segments[seg].days,
                "dropped": [(d.isoformat(), why)
                            for d, why in ref.by_dest[dest].segments[seg].dropped],
                "binding": [(d.isoformat(), why)
                            for d, why in ref.by_dest[dest].segments[seg].binding_days],
            } for seg in core.SEGMENTS
        } for dest in core.DESTINATIONS
    }
    return out


def _reconciliation(ctx):
    """三种单位各自对回:已完成行程 = 归并后出游 + 归并差。"""
    rows = {}
    for scenario in core.SCENARIOS:
        outings = ctx.outings[scenario]
        traveled = [o for o in outings if o.traveled]
        completed_trips = sum(len(o.completed) for o in outings)
        rows[scenario] = {
            "visible_trips": ctx.visible_trips[scenario],
            "completed_trips": completed_trips,
            "cancelled_trips": ctx.visible_trips[scenario] - completed_trips,
            "outings": len(traveled),
            "merge_reduction": completed_trips - len(traveled),
            "rooms": sum(o.rooms for o in traveled),
            "entries": sum(o.entries for o in traveled),
            "merged_groups": [
                {"legs": [t.trip_id for t in o.legs], "by": list(o.merged_by)}
                for o in outings if len(o.legs) > 1
            ],
            "candidate_outings": [
                {"legs": [t.trip_id for t in o.legs],
                 "candidates": list(o.candidates)}
                for o in ctx.candidate_outings[scenario]
            ],
        }
    return rows


def _comparability(ctx):
    sources = {}
    for source in ctx.dataset.sources:
        ranges = ctx.cells.comparable_ranges(
            source, ctx.dataset.data_start, ctx.dataset.data_end)
        sources[source] = [(a.isoformat(), b.isoformat()) for a, b in ranges]
    marks = [
        {"route": f"{r.source}→{r.destination}", "day": r.departure.isoformat(),
         "pressure": r.pressure, "reason": r.reason}
        for r in sorted(ctx.dataset.route_status,
                        key=lambda r: (r.departure, r.source))
    ]
    return {"complete_ranges": sources, "route_marks": marks}


def _maturity(ctx):
    """各来源窗口加肩部内、出发行程可能尚未入账的日期(记录滞后)。"""
    out = {}
    for source in ctx.dataset.sources:
        scal = ctx.calendars.get((source, "P"))
        days = core.immature_days(scal, ctx.as_of, ctx.dataset.data_start,
                                  ctx.dataset.data_end) if scal else []
        if days:
            out[source] = [d.isoformat() for d in days]
    return out


def analyze(dataset, as_of, compare_as_of=None):
    ctx = core.build_context(dataset, as_of)
    contexts = {as_of: ctx}

    def get_context(day):
        if day not in contexts:
            contexts[day] = core.build_context(dataset, day)
        return contexts[day]

    claim_assessments = []
    conflicts = claims_mod.detect_conflicts(dataset.claims, ctx)
    for claim in dataset.claims:
        assess = claims_mod.evaluate_claim(claim, ctx)
        assess.conflicts = tuple(conflicts.get(claim.claim_id, ()))
        assess.audit = claims_mod.audit_issued(claim, ctx, get_context)
        claim_assessments.append(assess)

    results = {
        "as_of": as_of.isoformat(),
        "data_range": (dataset.data_start.isoformat(),
                       dataset.data_end.isoformat()),
        "inputs": {
            "trips_total": len(dataset.trips),
            "visible_trips": dict(ctx.visible_trips),
            "visible_links": dict(ctx.visible_links),
            "calendars": [
                {"calendar_id": r.calendar_id, "source": r.source,
                 "grade": r.grade, "version": r.version,
                 "issued_at": r.issued_at.isoformat()}
                for r in dataset.calendars
            ],
        },
        "exposure": _exposure_summary(ctx),
        "comparability": _comparability(ctx),
        "maturity": _maturity(ctx),
        "reconciliation": _reconciliation(ctx),
        "decomposition": {s: _decomp_summary(ctx, s) for s in dataset.sources},
        "controls": [
            {"source": c.source, "destination": c.destination,
             "control": c.control_source, "valid": c.valid,
             "reasons": list(c.reasons), "control_delta": c.control_delta}
            for c in ctx.controls
        ],
        "claims": [_assessment_dict(a) for a in claim_assessments],
    }
    if compare_as_of is not None:
        results["compare"] = _compare(dataset, get_context(compare_as_of), ctx,
                                      compare_as_of)
    return results


def _exposure_summary(ctx):
    out = {}
    for (source, grade), scal in sorted(ctx.calendars.items()):
        row = scal.row
        out[f"{source}:{grade}"] = {
            "calendar_id": row.calendar_id if row else None,
            "version": row.version if row else None,
            "announced": [d.isoformat() for d in scal.announced] if scal.announced else None,
            "holidays": sorted(d.isoformat() for d in scal.holidays),
            "front_shoulder": [d.isoformat() for d in scal.front_shoulder]
            if scal.front_shoulder else None,
            "back_shoulder": [d.isoformat() for d in scal.back_shoulder]
            if scal.back_shoulder else None,
        }
    return out


def _assessment_dict(a):
    return {
        "claim_id": a.claim.claim_id,
        "destination": a.claim.destination,
        "sources": list(a.claim.sources),
        "window": [a.claim.first.isoformat(), a.claim.last.isoformat()],
        "type": a.claim.claim_type,
        "unit": a.unit,
        "reported": a.claim.reported_count,
        "status": a.claim.status,
        "value_range": [round(a.value_range[0], 2), round(a.value_range[1], 2)],
        "scenario_ranges": {s: [round(r[0], 2), round(r[1], 2)]
                            for s, r in a.scenario_ranges.items()},
        "verdict": a.verdict,
        "reasons": list(a.reasons),
        "support": list(a.support),
        "offsets": list(a.offsets),
        "conflicts": list(a.conflicts),
        "audit": a.audit,
    }


def _compare(dataset, ctx_old, ctx_new, old_date):
    """两个截止日之间的复核差异:材料变化与引用结论变化。"""
    changes = []

    def versions(ctx):
        return {k: (s.row.calendar_id if s.row else None)
                for k, s in ctx.calendars.items()}

    vo, vn = versions(ctx_old), versions(ctx_new)
    for key in sorted(set(vo) | set(vn)):
        if vo.get(key) != vn.get(key):
            changes.append(f"校历 {key[0]}:{key[1]} 有效版本 {vo.get(key)} → {vn.get(key)}")
    to, tn = ctx_old.visible_trips["strict"], ctx_new.visible_trips["strict"]
    if to != tn:
        changes.append(f"可见行程 {to} → {tn}")
    for scenario in core.SCENARIOS:
        lo, ln = ctx_old.visible_links[scenario], ctx_new.visible_links[scenario]
        if lo != ln:
            changes.append(f"{scenario} 口径可见接续凭证 {lo} → {ln}")

    verdict_changes = []
    for claim in dataset.claims:
        old = claims_mod.evaluate_claim(claim, ctx_old)
        new = claims_mod.evaluate_claim(claim, ctx_new)
        if old.verdict != new.verdict or old.value_range != new.value_range:
            verdict_changes.append({
                "claim_id": claim.claim_id,
                "then": {"verdict": old.verdict,
                         "range": [round(old.value_range[0], 2),
                                   round(old.value_range[1], 2)]},
                "now": {"verdict": new.verdict,
                        "range": [round(new.value_range[0], 2),
                                  round(new.value_range[1], 2)]},
            })
    return {"from": old_date.isoformat(), "to": ctx_new.as_of.isoformat(),
            "material_changes": changes, "claim_changes": verdict_changes}


# ---------------------------------------------------------------- Markdown

def _fmt(value):
    return f"{value:+.1f}" if isinstance(value, float) else f"{value:+d}"


def _fmt_range(pair, digits=1):
    lo, hi = pair
    if abs(lo - hi) < 1e-9:
        return f"{lo:+.{digits}f}"
    return f"[{lo:+.{digits}f}, {hi:+.{digits}f}]"


def render_markdown(results):
    lines = []
    w = lines.append
    w("# 秋假新增出游与跨城替代归因——增量说明")
    w("")
    w(f"- 截止日(as-of):**{results['as_of']}**;"
      f"数据范围 {results['data_range'][0]} .. {results['data_range'][1]}")
    w(f"- 可见行程:strict/loose 口径均为 "
      f"{results['inputs']['visible_trips']['strict']} 条;"
      f"可见接续凭证 {results['inputs']['visible_links']['strict']} / "
      f"{results['inputs']['visible_links']['loose']} 条")
    w("- 口径:主窗口为各公告放假区间,肩部各延伸七天;净增为来源在主窗口加"
      "肩部的全去向净增(家庭出游次数);占用量为出票房间数;景点核销人次单列。"
      "三种单位分别对回,不互相换算。")
    w("- 归并:equivalent 凭证确认同一次出行;possible 仅在 loose 口径归并。"
      "候选来源出游在联盟总量中只计一次,对单一来源给出界限。")
    w("")

    _render_exposure(w, results)
    _render_comparability(w, results)
    _render_decomposition(w, results)
    _render_reconciliation(w, results)
    _render_claims(w, results)
    _render_compare(w, results)
    _render_footer(w, results)
    return "\n".join(lines) + "\n"


def _render_exposure(w, results):
    w("## 1. 假期暴露窗口(按截止日可见校历)")
    w("")
    w("| 来源:年级 | 采用版本 | 公告区间 | 实际假期日 | 前肩部 | 后肩部 |")
    w("|---|---|---|---|---|---|")
    for key, e in results["exposure"].items():
        announced = "..".join(e["announced"]) if e["announced"] else "无公告假期"
        holidays = "、".join(d[5:] for d in e["holidays"]) or "—"
        front = "..".join(e["front_shoulder"]) if e["front_shoulder"] else "—"
        back = "..".join(e["back_shoulder"]) if e["back_shoulder"] else "—"
        w(f"| {key} | {e['calendar_id']}(v{e['version']}) | {announced} "
          f"| {holidays} | {front} | {back} |")
    w("")
    w("假期暴露按家庭在来源地实际可用的校历判断:区间内返校例外日不计暴露,"
      "区间外调休例外日计入。")
    w("")


def _render_comparability(w, results):
    w("## 2. 可比性与支撑")
    w("")
    w("各来源合并覆盖 complete 的可比子范围(仅这些日期参与基线与窗口比较,"
      "complete 且无出行才记零):")
    w("")
    for source, ranges in results["comparability"]["complete_ranges"].items():
        text = "、".join(f"{a}..{b}" for a, b in ranges)
        w(f"- **{source}**:{text}")
    w("")
    if results["comparability"]["route_marks"]:
        w("路向异常登记:")
        w("")
        for m in results["comparability"]["route_marks"]:
            label = "供给受挤占(binding),不得作未受影响对照" \
                if m["pressure"] == "binding" else "无法按常态接待(closed),该日不可比"
            w(f"- {m['day']} {m['route']}:{label}——{m['reason']}")
        w("")
    if results["maturity"]:
        w("行程入账成熟度(记录滞后约3日,以下日期数值为暂估下界):")
        w("")
        for source, days in results["maturity"].items():
            w(f"- **{source}**:{days[0]} 起 {len(days)} 天")
        w("")
    valid = [c for c in results["controls"] if c["valid"]]
    invalid = [c for c in results["controls"] if not c["valid"]]
    w(f"对照路向评估:可用 {len(valid)} 条,排除 {len(invalid)} 条。")
    w("")
    if valid:
        w("| 路向 | 对照来源 | 对照同期净变化 |")
        w("|---|---|---|")
        for c in valid:
            w(f"| {c['source']}→{c['destination']} | {c['control']} "
              f"| {_fmt(round(c['control_delta'], 1))} |")
        w("")
    if invalid:
        w("被排除的对照(附原因):")
        w("")
        for c in invalid:
            w(f"- {c['source']}→{c['destination']} 对照 {c['control']}:"
              + ";".join(c["reasons"]))
        w("")


def _render_decomposition(w, results):
    w("## 3. 来源地分解:净增、日期转移、目的地重新分布")
    w("")
    w("数值为相对参考日(窗口加肩部以外、覆盖完整、路向正常)星期匹配基线的差;"
      "区间形式为候选归属界限,两种归并口径分别列出。")
    w("")
    for source, dec in results["decomposition"].items():
        exposure = results["exposure"].get(f"{source}:P", {})
        if not exposure.get("announced"):
            w(f"### 来源 {source}")
            w("")
            w("无公告假期,不作窗口分解;该来源用作其他来源的对照。")
            w("")
            continue
        w(f"### 来源 {source}")
        w("")
        w("| 口径 | 全去向净增(次) | 其中日期转移 | 其中目的地重新分布 |")
        w("|---|---|---|---|")
        for scenario in core.SCENARIOS:
            d = dec["derived"][scenario]
            label = "strict(仅确认凭证)" if scenario == "strict" \
                else "loose(含待核对凭证)"
            w(f"| {label} | {_fmt_range(d['net'])} "
              f"| {_fmt_range(d['date_shift'])} | {_fmt_range(d['redistribution'])} |")
        w("")
        w("分去向增减(家庭出游次数,全口径包络):")
        w("")
        w("| 去向 | 窗口内 | 肩部 | 合计 |")
        w("|---|---|---|---|")
        units = dec["units"]["outings"]["destinations"]
        for dest in core.DESTINATIONS:
            d = units[dest]
            w(f"| {DEST_LABELS[dest]} | {_fmt_range(d['window'])} "
              f"| {_fmt_range(d['shoulder'])} | {_fmt_range(d['total'])} |")
        w("")
        rooms = dec["units"]["rooms"]["destinations"]
        entries = dec["units"]["entries"]["destinations"]
        w("占用与核销(合计增减):房间 "
          + "、".join(f"{DEST_LABELS[dest]} {_fmt_range(rooms[dest]['total'])}"
                      for dest in core.DESTINATIONS)
          + ";核销人次 "
          + "、".join(f"{DEST_LABELS[dest]} {_fmt_range(entries[dest]['total'])}"
                      for dest in core.DESTINATIONS) + "。")
        w("")
        if dec["notes"]:
            for note in dec["notes"]:
                w(f"- 注意:{note}")
            w("")
        dropped = [(dest, seg, d)
                   for dest, segs in dec["detail"].items()
                   for seg, s in segs.items() for d in s["dropped"]]
        binding = [(dest, seg, d)
                   for dest, segs in dec["detail"].items()
                   for seg, s in segs.items() for d in s["binding"]]
        if dropped:
            w("- 不可比日(已两侧剔除):"
              + ";".join(f"{dest} {SEGMENT_LABELS[seg]} {d[0]}({d[1]})"
                         for dest, seg, d in dropped))
        if binding:
            w("- 供给受限日(计入但不得作对照):"
              + ";".join(f"{dest} {SEGMENT_LABELS[seg]} {d[0]}({d[1]})"
                         for dest, seg, d in binding))
        if dropped or binding:
            w("")


def _render_reconciliation(w, results):
    w("## 4. 单位对回与归并明细")
    w("")
    w("| 口径 | 可见行程 | 已完成 | 归并后出游 | 归并差 | 房间合计 | 核销合计 |")
    w("|---|---|---|---|---|---|---|")
    for scenario, r in results["reconciliation"].items():
        w(f"| {scenario} | {r['visible_trips']} | {r['completed_trips']} "
          f"| {r['outings']} | {r['merge_reduction']} | {r['rooms']} | {r['entries']} |")
    w("")
    for scenario, r in results["reconciliation"].items():
        for g in r["merged_groups"]:
            w(f"- {scenario} 归并:{' + '.join(g['legs'])}(凭证 {', '.join(g['by'])})")
        for c in r["candidate_outings"]:
            w(f"- {scenario} 候选出游:{' + '.join(c['legs'])},"
              f"候选 {'|'.join(c['candidates'])},联盟总量计一次,单一来源给界限")
    w("")


def _render_claims(w, results):
    w("## 5. 联报引用核对")
    w("")
    w("| 引用 | 类型 | 申报 | 口径范围 | 结论 |")
    w("|---|---|---|---|---|")
    for c in results["claims"]:
        label = claims_mod.VERDICT_LABELS[c["verdict"]]
        unit = "次" if c["unit"] == "outings" else "间"
        w(f"| {c['claim_id']}({c['destination']},{'/'.join(c['sources'])},"
          f"{c['window'][0][5:]}..{c['window'][1][5:]}) "
          f"| {c['type']} | {c['reported']}{unit} "
          f"| {_fmt_range(tuple(c['value_range']))} | {label} |")
    w("")
    for c in results["claims"]:
        w(f"### {c['claim_id']} 明细")
        w("")
        for reason in c["reasons"]:
            w(f"- 结论依据:{reason}")
        for note in c["support"]:
            w(f"- 可比性:{note}")
        for note in c["offsets"]:
            w(f"- 抵消检查:{note}")
        for note in c["conflicts"]:
            w(f"- 交叉引用:{note}")
        if c["scenario_ranges"]:
            sr = c["scenario_ranges"]
            reported = c["reported"]
            in_strict = sr["strict"][0] - 1 <= reported <= sr["strict"][1] + 1
            in_loose = sr["loose"][0] - 1 <= reported <= sr["loose"][1] + 1
            sensitivity = "两种口径下申报值结论一致" if in_strict == in_loose \
                else "结论随归并口径变化,发布前须确认待核对凭证"
            w(f"- 归并敏感性:strict {_fmt_range(tuple(sr['strict']))},"
              f"loose {_fmt_range(tuple(sr['loose']))};{sensitivity}")
        if c["audit"]:
            a = c["audit"]
            cal_then = "、".join(f"{k}={v}" for k, v in
                                 a["basis_then"]["calendars"].items())
            cal_now = "、".join(f"{k}={v}" for k, v in
                                a["basis_now"]["calendars"].items())
            w(f"- 已发复核:{c['claim_id']} 于 {a['basis_then']['as_of']} 发出,"
              f"依据校历 {cal_then},当时范围 "
              f"{_fmt_range(tuple(a['basis_then']['value_range']))}"
              f"({claims_mod.VERDICT_LABELS[a['basis_then']['verdict']]});"
              f"当前依据 {cal_now},范围 "
              f"{_fmt_range(tuple(a['basis_now']['value_range']))}"
              f"→ **{a['outcome']}**")
            for change in a["material_changes"]:
                w(f"  - 材料变化:{change}")
        w("")


def _render_compare(w, results):
    if "compare" not in results:
        return
    cmp_ = results["compare"]
    w(f"## 6. 复核对照:{cmp_['from']} → {cmp_['to']}")
    w("")
    if cmp_["material_changes"]:
        w("材料变化:")
        for c in cmp_["material_changes"]:
            w(f"- {c}")
        w("")
    if cmp_["claim_changes"]:
        w("引用结论变化:")
        w("")
        for c in cmp_["claim_changes"]:
            w(f"- {c['claim_id']}:{c['then']['verdict']} "
              f"{_fmt_range(tuple(c['then']['range']))} → "
              f"{c['now']['verdict']} {_fmt_range(tuple(c['now']['range']))}")
        w("")
    if not cmp_["material_changes"] and not cmp_["claim_changes"]:
        w("两个截止日之间无材料或结论变化。")
        w("")


def _render_footer(w, results):
    w("## 复核指引")
    w("")
    w("- 收到新校历或行程澄清后,以新的截止日重算:"
      "`python3 -m analysis --as-of YYYY-MM-DD`")
    w("- 对照两个截止日:`python3 -m analysis --as-of YYYY-MM-DD "
      "--compare-as-of YYYY-MM-DD`")
    w("- 机读结果随报告输出为 report.json,已发引用按其发出日可见材料复核。")
    w("")
