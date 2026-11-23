"""命令行入口:python3 -m analysis [--as-of 日期] [--data 目录] [--out 目录]
[--compare-as-of 日期]

生成 report.md(增量说明)与 report.json(机读结果)。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from . import report as report_mod
from .model import load


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (dt.date, dt.datetime)):
        return obj.isoformat()
    if isinstance(obj, float):
        return round(obj, 3)
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python3 -m analysis",
        description="错峰秋假新增出游与跨城替代归因分析")
    parser.add_argument("--data", default="data", help="数据目录(默认 data)")
    parser.add_argument("--out", default="report", help="输出目录(默认 report)")
    parser.add_argument("--as-of", default=None,
                        help="截止日 YYYY-MM-DD(默认今天);只采用截止时可见的"
                             "校历、行程与接续凭证")
    parser.add_argument("--compare-as-of", default=None,
                        help="对照截止日 YYYY-MM-DD,输出两个截止日间的复核差异")
    args = parser.parse_args(argv)

    as_of = dt.date.fromisoformat(args.as_of) if args.as_of else dt.date.today()
    compare = dt.date.fromisoformat(args.compare_as_of) \
        if args.compare_as_of else None

    dataset = load(args.data)
    results = report_mod.analyze(dataset, as_of, compare_as_of=compare)
    markdown = report_mod.render_markdown(results)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(markdown, encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps(_jsonable(results), ensure_ascii=False, indent=2),
        encoding="utf-8")

    verdicts = {c["claim_id"]: c["verdict"] for c in results["claims"]}
    print(f"截止 {as_of}:报告已写入 {out_dir}/report.md 与 report.json")
    for claim in results["claims"]:
        lo, hi = claim["value_range"]
        print(f"  {claim['claim_id']} [{claim['type']}] 申报 {claim['reported']} "
              f"口径 [{lo:+.1f}, {hi:+.1f}] → {claim['verdict']}")
    if compare:
        n = len(results["compare"]["claim_changes"])
        print(f"对照 {compare}:材料变化 {len(results['compare']['material_changes'])} 项,"
              f"引用结论变化 {n} 项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
