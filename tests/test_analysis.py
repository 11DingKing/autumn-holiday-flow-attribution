"""分析工具的口径测试:校历版本、归并、候选界限、可比单元、分解恒等式、
引用核对与已发复核。运行:python3 -m unittest discover -s tests -v
"""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis import claims as claims_mod
from analysis import core
from analysis import report as report_mod
from analysis.model import load

DATA = Path(__file__).resolve().parents[1] / "data"
FULL = dt.date(2026, 12, 10)   # 全部行程已入账
EARLY = dt.date(2026, 11, 22)  # 部分窗口行程尚未入账
ISSUED = dt.date(2026, 11, 20) # CL1 发出日


class CalendarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)

    def test_version_visible_at_cutoff(self):
        cals = core.effective_calendars(self.ds.calendars, ISSUED)
        self.assertEqual(cals[("A", "P")].calendar_id, "C-A1")
        cals = core.effective_calendars(self.ds.calendars, EARLY)
        self.assertEqual(cals[("A", "P")].calendar_id, "C-A2")

    def test_exception_class_removes_day(self):
        cals = core.build_source_calendars(self.ds, EARLY)
        scal = cals[("A", "P")]
        self.assertEqual(scal.holidays, frozenset(
            {dt.date(2026, 11, 12), dt.date(2026, 11, 14)}))
        self.assertEqual(scal.classify(dt.date(2026, 11, 13)), core.HOLE)
        self.assertEqual(scal.classify(dt.date(2026, 11, 11)), core.FRONT)
        self.assertEqual(scal.classify(dt.date(2026, 11, 15)), core.BACK)
        self.assertEqual(scal.classify(dt.date(2026, 11, 1)), core.OUTSIDE)

    def test_source_without_holiday(self):
        cals = core.build_source_calendars(self.ds, FULL)
        self.assertIsNone(cals[("D", "P")].announced)
        self.assertEqual(cals[("D", "P")].classify(dt.date(2026, 11, 13)),
                         core.OUTSIDE)


class OutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)

    def test_equivalent_merges_cancelled_and_completed(self):
        outings, _, _ = core.build_outings(self.ds, FULL, "strict")
        merged = [o for o in outings if len(o.legs) > 1]
        self.assertEqual(len(merged), 1)
        legs = {t.trip_id for t in merged[0].legs}
        self.assertEqual(legs, {"TX1", "TX2"})
        # 取消段不计出行,代表行程为已完成段
        self.assertEqual(merged[0].representative.trip_id, "TX2")
        self.assertEqual(merged[0].rooms, 1)

    def test_possible_only_in_loose(self):
        strict, _, links_s = core.build_outings(self.ds, FULL, "strict")
        loose, _, links_l = core.build_outings(self.ds, FULL, "loose")
        self.assertEqual(links_s, 1)
        self.assertEqual(links_l, 3)
        n = lambda os: sum(1 for o in os if o.traveled)
        self.assertEqual(n(strict), 893)
        self.assertEqual(n(loose), 891)

    def test_link_visibility_at_cutoff(self):
        # L3 recorded_at=2026-12-04,EARLY 时不可见
        _, _, links_early = core.build_outings(self.ds, EARLY, "loose")
        self.assertEqual(links_early, 2)

    def test_units_reconcile(self):
        for scenario in core.SCENARIOS:
            outings, _, _ = core.build_outings(self.ds, FULL, scenario)
            traveled = [o for o in outings if o.traveled]
            completed = [t for t in self.ds.trips
                         if t.state == "completed"
                         and t.recorded_at <= FULL]
            self.assertEqual(sum(o.rooms for o in traveled),
                             sum(t.rooms for t in completed))
            self.assertEqual(sum(o.entries for o in traveled),
                             sum(t.entries for t in completed))
            self.assertEqual(len(traveled) +
                             sum(len(o.completed) - 1 for o in traveled),
                             len(completed))

    def test_candidate_outings(self):
        strict, _, _ = core.build_outings(self.ds, FULL, "strict")
        cand = [o for o in strict if not o.source and o.candidates]
        self.assertEqual(len(cand), 2)
        self.assertEqual(cand[0].candidates, ("A:P", "B:P"))


class CellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)
        cls.cells = core.CellIndex(cls.ds)

    def test_pooled_status(self):
        self.assertEqual(self.cells.pooled("B", dt.date(2026, 11, 20)),
                         "partial")   # ch1 gap + ch2 complete
        self.assertEqual(self.cells.pooled("A", dt.date(2026, 11, 13)),
                         "complete")
        self.assertEqual(self.cells.pooled("E", dt.date(2026, 11, 3)),
                         "partial")   # ch2 首次接入

    def test_comparable_ranges(self):
        ranges = self.cells.comparable_ranges(
            "B", self.ds.data_start, self.ds.data_end)
        self.assertEqual(ranges, [(dt.date(2026, 11, 1), dt.date(2026, 11, 19)),
                                  (dt.date(2026, 11, 22), dt.date(2026, 12, 7))])
        ranges_e = self.cells.comparable_ranges(
            "E", self.ds.data_start, self.ds.data_end)
        self.assertEqual(ranges_e[0][0], dt.date(2026, 11, 9))


class DecompTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)
        cls.ctx = core.build_context(cls.ds, FULL)

    def test_identities(self):
        for (scenario, bound, source, unit), dec in self.ctx.decomps.items():
            if unit != "outings":
                continue
            self.assertAlmostEqual(dec.net(),
                                   dec.gross_gain() + dec.gross_loss())
            self.assertAlmostEqual(dec.redistribution(),
                                   min(dec.gross_gain(), -dec.gross_loss()))
            self.assertGreaterEqual(dec.date_shift(), 0.0)

    def test_candidate_bounds_ordered(self):
        low = self.ctx.decomps[("strict", "low", "A", "outings")]
        high = self.ctx.decomps[("strict", "high", "A", "outings")]
        self.assertLessEqual(low.net(), high.net())

    def test_closed_route_day_dropped(self):
        dec = self.ctx.decomps[("strict", "low", "A", "outings")]
        hole = dec.by_dest["R2"].segments[core.HOLE]
        dropped = {d.isoformat(): why for d, why in hole.dropped}
        self.assertIn("2026-11-13", dropped)
        self.assertEqual(dropped["2026-11-13"], "路向关闭")

    def test_binding_day_kept_but_flagged(self):
        dec = self.ctx.decomps[("strict", "low", "C", "outings")]
        holiday = dec.by_dest["R1"].segments[core.HOLIDAY]
        self.assertIn(dt.date(2026, 11, 27),
                      [d for d, _ in holiday.binding_days])

    def test_zero_only_when_complete(self):
        # A→R2 2026-11-06 覆盖 complete 且无出行:参考日中应计为 0
        dec = self.ctx.decomps[("strict", "low", "A", "outings")]
        friday = dt.date(2026, 11, 6).weekday()
        self.assertGreaterEqual(dec.baseline["counts"]["R2"][friday], 1)
        # B 11-20 覆盖 partial:不计零,从窗口剔除
        dec_b = self.ctx.decomps[("strict", "low", "B", "outings")]
        dropped = {d.isoformat() for d, _ in
                   dec_b.by_dest["R1"].segments[core.HOLIDAY].dropped}
        self.assertIn("2026-11-20", dropped)

    def test_maturity_excludes_unrecorded_days(self):
        ctx_early = core.build_context(self.ds, EARLY)
        dec = ctx_early.decomps[("strict", "low", "A", "outings")]
        back = dec.by_dest["R1"].segments[core.BACK]
        reasons = {d.isoformat(): why for d, why in back.dropped}
        self.assertEqual(reasons.get("2026-11-20"), "行程入账中")

    def test_controls(self):
        by = {(c.source, c.destination, c.control_source): c
              for c in self.ctx.controls}
        # D→R1 在 A 公告窗口内受挤占,不能作为未受影响对照
        self.assertFalse(by[("A", "R1", "D")].valid)
        self.assertIn("binding", by[("A", "R1", "D")].reasons[0])
        # D→R2 无异常,可作为对照
        self.assertTrue(by[("A", "R2", "D")].valid)
        # 同期在假排除
        self.assertFalse(by[("A", "R1", "B")].valid)


class ClaimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)
        cls.results = report_mod.analyze(cls.ds, FULL)
        cls.by_id = {c["claim_id"]: c for c in cls.results["claims"]}

    def test_all_claims_revise_at_full_data(self):
        for cid in ("CL1", "CL2", "CL3", "CL4"):
            self.assertEqual(self.by_id[cid]["verdict"], "revise", cid)

    def test_net_claim_magnitude(self):
        lo, hi = self.by_id["CL1"]["value_range"]
        self.assertLess(hi, 5)      # 申报 21 远超口径
        self.assertGreater(lo, -5)

    def test_double_use_conflict(self):
        self.assertTrue(any("CL2" in n for n in self.by_id["CL1"]["conflicts"]))
        self.assertTrue(any("CL1" in n for n in self.by_id["CL2"]["conflicts"]))
        # 口径不同的相交提示不得指向自身
        self.assertFalse(any("CL3 范围相交" in n and "与 CL3" in n
                             for n in self.by_id["CL3"]["conflicts"]))

    def test_receiving_offsets(self):
        offsets = self.by_id["CL3"]["offsets"]
        self.assertTrue(any("日期转移抵消" in n for n in offsets))
        self.assertTrue(any("不能单独作为联盟新增客流" in n for n in offsets))

    def test_issued_audit(self):
        audit = self.by_id["CL1"]["audit"]
        self.assertEqual(audit["outcome"], "须修订")
        self.assertEqual(audit["basis_then"]["as_of"], "2026-11-20")
        self.assertEqual(audit["basis_then"]["calendars"], {"A:P": "C-A1"})
        self.assertEqual(audit["basis_now"]["calendars"], {"A:P": "C-A2"})
        self.assertTrue(any("校历版本变化" in c
                            for c in audit["material_changes"]))

    def test_early_cutoff_descriptive(self):
        results = report_mod.analyze(self.ds, EARLY)
        for c in results["claims"]:
            self.assertEqual(c["verdict"], "descriptive", c["claim_id"])

    def test_candidate_assignment_enumeration(self):
        ctx = core.build_context(self.ds, FULL)
        loose_assign = claims_mod._assignments(ctx.candidate_outings["loose"])
        strict_assign = claims_mod._assignments(ctx.candidate_outings["strict"])
        self.assertEqual(len(loose_assign), 2)   # 1 个候选出游 × 2 来源
        self.assertEqual(len(strict_assign), 4)  # 2 个候选出游 × 2 来源
        # 每个归属方案恰好把出游分到一个来源
        for assign in loose_assign:
            self.assertIn(list(assign.values())[0], ("A", "B"))


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = load(DATA)

    def test_reconciliation_rows(self):
        results = report_mod.analyze(self.ds, FULL)
        rec = results["reconciliation"]
        self.assertEqual(rec["strict"]["outings"], 893)
        self.assertEqual(rec["loose"]["outings"], 891)
        self.assertEqual(rec["strict"]["rooms"], rec["loose"]["rooms"])
        self.assertEqual(rec["strict"]["entries"], rec["loose"]["entries"])

    def test_compare_mode(self):
        results = report_mod.analyze(self.ds, FULL, compare_as_of=ISSUED)
        cmp_ = results["compare"]
        self.assertTrue(any("C-A1" in c and "C-A2" in c
                            for c in cmp_["material_changes"]))
        changed = {c["claim_id"] for c in cmp_["claim_changes"]}
        self.assertIn("CL1", changed)

    def test_markdown_renders(self):
        results = report_mod.analyze(self.ds, FULL)
        text = report_mod.render_markdown(results)
        for marker in ("假期暴露窗口", "可比性与支撑", "净增、日期转移、目的地重新分布",
                       "单位对回", "联报引用核对", "复核指引"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
