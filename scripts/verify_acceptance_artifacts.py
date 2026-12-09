# -*- coding: utf-8 -*-
"""验收制品独立核验器（只读，stdlib）。

不经过验收驱动脚本的内存对象，直接从磁盘读取：
  acceptance/manifest.json、acceptance/五轮记录.jsonl、
  acceptance/红态摘要-01.json、红态摘要-02.json、绿态摘要-01.json、绿态摘要-02.json

逐条核对任务定死项：
  1. 恰好四份摘要：红态×2、绿态×2；时间戳唯一且严格递增；
  2. 每份含必填字段 异常退出/偷渡/异常缺口/耗时，耗时为数值且 ≤8000ms，上限字段=8000；
  3. 红态显式「未通过」并带红门失败原值；对读未收口集合在
     顶层 / 导出响应 / 对读栏 / 同轮一致性 四处一致，正文叙述条数与逐条原值一致；
  4. 绿态显式「通过」、五门全绿、三零值、对读集合为空、正文与灯同绿；
  5. 同轮三面（收口灯/对读栏/导出摘要）齐备，且 check 与 export 两次同状态扫描的
     逐门通过结论、红门集合、计数门原值一致（复算制品内嵌的 同轮一致性 块）；
  6. 邻包已收口集合未被顺带改写（红②仅允许 P04「空表查找落空」在触动包内丢失）；
  7. 五轮记录两种顺序各≥2、每轮班况扫描增量>0、最终进程异常=0；
  8. manifest 总开关 全部校验通过=true。

退出码：0 全部通过；1 存在失败项。
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "acceptance"
FILES = [
    "红态摘要-01.json",
    "红态摘要-02.json",
    "绿态摘要-01.json",
    "绿态摘要-02.json",
]
REQUIRED = ["异常退出", "偷渡", "异常缺口", "耗时"]
GATES = {"进程异常", "偷渡句", "异常缺口", "收口耗时", "演练未过"}
CAP_MS = 8000.0


def main() -> int:
    fails: list[str] = []
    passes = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal passes
        if cond:
            passes += 1
            print(f"PASS {msg}")
        else:
            fails.append(msg)
            print(f"FAIL {msg}")

    manifest = json.loads((ART / "manifest.json").read_text(encoding="utf-8"))
    docs = [json.loads((ART / f).read_text(encoding="utf-8")) for f in FILES]

    check(manifest.get("全部校验通过") is True and manifest.get("错误") == [],
          f"manifest 全部校验通过=true 且错误为空（{manifest.get('错误')}）")
    check(
        manifest.get("四份时间戳严格递增") is True
        and manifest.get("每轮班况扫描次数均上升") is True
        and manifest.get("最终班况进程异常计数") == 0,
        "manifest 总开关：时间戳递增 / 扫描次数上升 / 进程异常=0",
    )
    jsonl = (ART / "五轮记录.jsonl").read_text(encoding="utf-8").strip().splitlines()
    check(len(manifest.get("五轮记录") or []) == 5 and len(jsonl) == 5,
          "manifest 与 五轮记录.jsonl 均为五轮")

    roles = [d.get("摘要类型") for d in docs]
    check(sorted(roles) == sorted(["红态", "红态", "绿态", "绿态"]),
          f"角色恰为红×2 绿×2：{roles}")

    stamps = [datetime.fromisoformat(d["时间戳"]) for d in docs]
    check(
        len({d["时间戳"] for d in docs}) == 4
        and all(stamps[i] < stamps[i + 1] for i in range(3)),
        "四份时间戳唯一且严格递增：" + " < ".join(d["时间戳"][11:23] for d in docs),
    )

    for f, d in zip(FILES, docs):
        rf = d.get("必填字段") or {}
        vals = {k: (rf.get(k) or {}).get("值", (rf.get(k) or {}).get("毫秒")) for k in REQUIRED}
        check(
            all(k in rf for k in REQUIRED)
            and all(isinstance(v, (int, float)) for v in vals.values()),
            f"{f} 四必填字段齐备且为数值 {vals}",
        )
        check(
            isinstance(vals["耗时"], (int, float))
            and 0 < vals["耗时"] <= CAP_MS
            and (rf.get("耗时") or {}).get("上限毫秒") == CAP_MS,
            f"{f} 耗时 {vals['耗时']}ms ∈ (0,8000] 且上限字段=8000（未改数字）",
        )

    for f, d in zip(FILES, docs):
        g1 = d.get("收口灯") or {}
        g2 = (d.get("导出响应") or {}).get("门槛") or {}
        check(set(g1) == set(g2) == GATES, f"{f} 收口灯五门在 check/export 两面齐备")

        verdict_aligned = all(
            bool((g1[n] or {}).get("通过")) == bool((g2[n] or {}).get("通过")) for n in g1
        )
        red1 = sorted(n for n, g in g1.items() if not g.get("通过"))
        red2 = sorted(n for n, g in g2.items() if not g.get("通过"))
        count_aligned = all(
            (g1[n] or {}).get("实际") == (g2[n] or {}).get("实际")
            for n in ("进程异常", "偷渡句", "异常缺口")
        )
        al = d.get("同轮一致性") or {}
        check(
            verdict_aligned and red1 == red2 and count_aligned and al.get("总判定") is True,
            f"{f} 同轮对齐复算：逐门结论一致={verdict_aligned} 红门={red1}/{red2} "
            f"计数原值一致={count_aligned} 制品块总判定={al.get('总判定')}",
        )
        tri = d.get("同轮三面齐备") or {}
        tri_keys = (
            "收口灯", "对读栏", "导出摘要", "结论同轮一致", "逐门结论一致",
            "红门集合一致", "对读集合一致", "全部齐备且对齐",
        )
        check(all(tri.get(k) is True for k in tri_keys),
              f"{f} 同轮三面齐备标记全部为 True")
        check(len((d.get("对读栏") or {}).get("条目") or []) >= 28,
              f"{f} 对读栏全表 {len((d.get('对读栏') or {}).get('条目') or [])} 行随制品留存")

        all_green = all(bool(g.get("通过")) for g in g2.values())
        check(
            (d.get("导出响应") or {}).get("整包通过") == all_green
            == d.get("整包通过") == d.get("收口灯全绿"),
            f"{f} 摘要结论与各门全绿同真假（{d.get('整包通过')}）",
        )

        titles_top = [r["标题"] for r in d.get("对读未收口集合") or []]
        titles_exp = [r["标题"] for r in (d.get("导出响应") or {}).get("对读未收口集合") or []]
        titles_col = [r["标题"] for r in (d.get("对读栏") or {}).get("对读未收口集合") or []]
        titles_al1 = al.get("对读未收口标题_检查轮派生") or []
        titles_al2 = al.get("对读未收口标题_导出集合") or []
        check(
            titles_top == titles_exp == titles_col == titles_al1 == titles_al2,
            f"{f} 对读未收口集合五处一致：{titles_top}",
        )

    for f, d in zip(FILES[:2], docs[:2]):
        body = d.get("导出摘要正文") or ""
        check(
            d.get("结论") == "未通过" and d.get("整包通过") is False
            and "结论：整包未通过" in body,
            f"{f} 显式标注「整包未通过」",
        )
        for n, g in ((d.get("导出响应") or {}).get("门槛") or {}).items():
            if not g.get("通过"):
                actual = g.get("实际", g.get("实际毫秒"))
                check(f"实际 {actual} / 上限" in body,
                      f"{f} 红门「{n}」失败原值 实际={actual} 已写入正文")
        unresolved = d.get("对读未收口集合") or []
        m = re.search(r"对读未收口集合（期望收口=是而实得未收口，共 (\d+) 条）", body)
        check(m is not None and int(m.group(1)) == len(unresolved),
              f"{f} 正文叙述未收口条数={m.group(1) if m else '?'} 与集合 {len(unresolved)} 一致")
        for r in unresolved:
            check(
                f"〔{r['包编号']}〕{r['标题']} · 实得 {r['状态']}" in body,
                f"{f} 正文逐条叙述原值：{r['包编号']} {r['标题']}（实得 {r['状态']}）",
            )
        nr = d.get("邻包保全对照") or {}
        check(nr.get("邻包集合未被顺带改写") is True and nr.get("邻包丢失") == [],
              f"{f} 邻包已收口集合零改写（本轮丢失={nr.get('丢失标题')}）")
        check((d.get("必填字段") or {}).get("异常退出", {}).get("值") == 0,
              f"{f} 班况进程异常计数=0")

    r1, r2 = docs[0], docs[1]
    check(
        (r1.get("必填字段") or {}).get("偷渡", {}).get("值") == 1
        and str(r1.get("造红方式")) == "smuggle",
        f"红态①为偷渡造红：偷渡原值=1，造红方式={r1.get('造红方式')}",
    )
    check(
        (r2.get("必填字段") or {}).get("异常缺口", {}).get("值") == 1
        and [r["标题"] for r in r2.get("对读未收口集合") or []] == ["空表查找落空"],
        "红态②为缺口造红：异常缺口原值=1，唯一未收口项=P04 空表查找落空",
    )
    nr2 = r2.get("邻包保全对照") or {}
    check(
        nr2.get("触动包内丢失") == ["空表查找落空"] and nr2.get("邻包丢失") == [],
        "红态②仅触动包 P04 内目标条丢失，邻包集合无损",
    )

    for f, d in zip(FILES[2:], docs[2:]):
        body = d.get("导出摘要正文") or ""
        cf = d.get("必填字段") or {}
        check(
            d.get("结论") == "通过" and d.get("红门") == []
            and all(g.get("通过") for g in ((d.get("导出响应") or {}).get("门槛") or {}).values()),
            f"{f} 绿态结论通过且五门全绿",
        )
        check(d.get("对读未收口集合") == [] and "对读未收口集合为空" in body,
              f"{f} 绿态对读未收口集合为空且正文同述")
        check(
            cf.get("异常退出", {}).get("值") == 0
            and cf.get("偷渡", {}).get("值") == 0
            and cf.get("异常缺口", {}).get("值") == 0,
            f"{f} 绿态核心三零值",
        )
        check(
            "上限 8000 ms = 8 秒" in body and (cf.get("耗时") or {}).get("上限秒") == 8.0,
            f"{f} 正文与字段均写明 8000ms=8 秒上限",
        )
        check((d.get("邻包保全对照") or {}).get("邻包集合未被顺带改写") is True,
              f"{f} 绿态邻包集合保全标记为真")

    oc = manifest.get("顺序覆盖") or {}
    check(oc.get("先导出再扫描", 0) >= 2 and oc.get("先扫描再导出", 0) >= 2,
          f"五轮顺序覆盖满足各≥2：{oc}")
    rounds = manifest.get("五轮记录") or []
    check(all((r.get("班况") or {}).get("增量", 0) > 0 for r in rounds) and len(rounds) == 5,
          f"五轮班况扫描次数均上升：{[ (r.get('班况') or {}).get('增量') for r in rounds ]}")
    orders = [r.get("顺序") for r in rounds]
    check(orders.count("export-check") >= 2 and orders.count("check-export") >= 2,
          f"两种执行顺序各≥2 轮：{orders}")
    check(manifest.get("最终班况进程异常计数") == 0, "manifest 记录最终进程异常=0")

    git_state = manifest.get("证明库git状态") or ""
    check(
        "TreeStep.lean" not in git_state and "MapStep.lean" not in git_state
        and "NatStep.lean" in git_state,
        "manifest 内嵌 git 状态：造红包 TreeStep/MapStep 已还原，仅 NatStep.lean 为修复改动",
    )

    print("\n" + "=" * 64)
    if fails:
        print(f"ARTIFACT VERIFICATION: {passes} PASS / {len(fails)} FAIL")
        for x in fails:
            print(" - " + x)
        return 1
    print(f"ARTIFACT VERIFICATION: ALL {passes} CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
