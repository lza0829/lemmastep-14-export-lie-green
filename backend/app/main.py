# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import DRILLS, PACKS
from .modules import 权威账本 as authority
from .modules import 导出闸 as export_gate
from .modules import 对读票 as compare_ticket
from .scanner import ProofWorkspace

PROOFS = Path(
    os.environ.get("证明目录")
    or os.environ.get("LEMMASSTEP_PROOFS")
    or str(Path(__file__).resolve().parents[2] / "proofs")
)
CHECK_MS_LIMIT = float(os.environ.get("收口耗时上限毫秒") or 8000)
GAP_LIMIT = int(os.environ.get("缺口上限") or 12)  # 底座故意留卡点，门闩看偷渡与进程

app = FastAPI(title="证阶")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = ProofWorkspace(PROOFS)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


class CheckBody(BaseModel):
    # 造红/收口轮可声明本轮触动的包号；邻包隔离据此只报触动包之外的已收口丢失
    触动包: str | None = None


def _gates(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    scan = extra.get("扫描") if extra else None
    if scan is None:
        scan = ws.full_scan()
    ms = float((extra or {}).get("耗时毫秒", scan.get("耗时毫秒", ws.stats.last_check_ms)))
    faults = int((extra or {}).get("进程异常合计", ws.stats.process_faults))
    fail_n = int((extra or {}).get("未过条数", 0))
    smuggle = int((scan.get("统计") or {}).get("偷渡句") or 0)
    unexpected = len(scan.get("异常条目") or [])
    # 同轮拨票：收口灯计算前先把卡点台/对读栏/导出拨到同一世代，
    # 使同票校验只反映快照本身的问题，而不是底座默认的世代撕裂。
    compare_ticket.拨同票()
    tear = compare_ticket.同票校验(scan)
    # 权威账空桩：门槛「异常缺口」跟扫描集合；若实现后改走选定轴
    auth = authority.整包是否过(scan)
    if auth is None:
        gap_ok = unexpected == 0 and not tear
    else:
        gap_ok = bool(auth) and not tear
    gates = {
        "进程异常": {
            "通过": faults == 0,
            "实际": faults,
            "上限": 0,
            "说明": "扫描/演练过程不得异常退出",
        },
        "偷渡句": {
            "通过": smuggle == 0,
            "实际": smuggle,
            "上限": 0,
            "说明": "禁止偷渡句残留",
        },
        "异常缺口": {
            "通过": gap_ok,
            "实际": unexpected + len(tear),
            "上限": 0,
            "说明": "该收口的条目不得仍留缺口；对读同票撕裂亦计入",
        },
        "收口耗时": {
            "通过": ms <= CHECK_MS_LIMIT,
            "实际毫秒": round(ms, 2),
            "上限毫秒": CHECK_MS_LIMIT,
            "说明": "单次整包扫描或整批演练耗时",
        },
        "演练未过": {
            "通过": fail_n == 0,
            "实际": fail_n,
            "上限": 0,
            "说明": "演练核对须全部成功",
        },
    }
    return gates


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "证阶"}


@app.get("/api/status")
def status():
    scan = ws.full_scan()
    return {
        "扫描次数": ws.stats.check_count,
        "演练次数": ws.stats.drill_count,
        "进程异常": ws.stats.process_faults,
        "已收口": scan["统计"]["已收口"],
        "未收口": scan["统计"]["未收口"],
        "偷渡句": scan["统计"]["偷渡句"],
        "包数": len(PACKS),
        "说明": "证阶证明工程运行中。证册、卡点、收口与禁偷渡均可在对应页查看。",
    }


@app.get("/api/catalog")
def catalog():
    return ws.catalog_view()


@app.get("/api/gaps")
def gaps():
    return {"缺口": ws.gap_view()}


@app.get("/api/aux")
def aux():
    return {"辅证": ws.aux_view()}


@app.post("/api/check/run")
def check_run(body: CheckBody | None = Body(default=None)):
    # 声明本轮触动包（缺省/空体视为无触动，复位为 None），供邻包隔离对照
    ws.set_touch_pack(body.触动包 if body is not None else None)
    # 先记住收口前已收口集合，供邻包隔离对照
    if ws._sealed_snapshot is None:
        ws.remember_sealed()
    scan = ws.full_scan()
    gates = _gates({"扫描": scan, "耗时毫秒": scan["耗时毫秒"]})
    # 邻包无违规且异常条目空时推进快照，避免误伤后续合法收口
    if not scan.get("邻包违规") and not scan.get("异常条目"):
        ws._sealed_snapshot = {
            r["标题"] for r in (scan.get("条目") or []) if r.get("状态") == "已收口"
        }
    return {
        "扫描": scan,
        "门槛": gates,
        "对读通道": compare_ticket.通道世代(),
    }


@app.get("/api/limits")
def limits():
    scan = ws.full_scan()
    return {"门槛": _gates({"扫描": scan}), "最近耗时毫秒": ws.stats.last_check_ms}


@app.get("/api/drills")
def drills():
    return {
        "演练": [
            {"编号": d["编号"], "标题": d["标题"], "说明": d["说明"], "期望": d["期望"]}
            for d in DRILLS
        ]
    }


@app.post("/api/drill/run")
def drill_run(body: DrillBody):
    try:
        row = ws.run_drill(body.编号)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    scan = ws.full_scan()
    gates = _gates(
        {
            "扫描": scan,
            "耗时毫秒": row["耗时毫秒"],
            "进程异常合计": row["进程异常"],
            "未过条数": 0 if row["核对通过"] else 1,
        }
    )
    return {"结果": row, "门槛": gates}


@app.post("/api/drill/run-all")
def drill_all():
    batch = ws.run_all_drills()
    scan = ws.full_scan()
    gates = _gates(
        {
            "扫描": scan,
            "耗时毫秒": batch["耗时毫秒"],
            "进程异常合计": batch["进程异常合计"],
            "未过条数": batch["未过条数"],
        }
    )
    batch["门槛"] = gates
    batch["整批通过"] = all(g["通过"] for g in gates.values())
    return batch


@app.get("/api/history")
def history():
    return {"记录": ws.stats.history[-200:]}


@app.get("/api/export/summary")
def export_summary(触动包: str | None = None):
    # 导出轮同样可声明触动包，使「先导出再扫描」顺序下两次扫描的邻包口径一致
    ws.set_touch_pack(触动包)
    # 同轮单一快照：本次扫描同时驱动收口灯各门、对读集合与摘要正文，
    # 不跨轮拼凑、不另起扫描口径。
    scan = ws.full_scan()
    gates = _gates({"扫描": scan})
    # 定死接线：导出闸返回的结论必须与本轮收口灯全绿同真假。
    # 若接线缺失返回 None，防御回退也只能是「各门全绿」，
    # 绝不再回退到「偷渡为 0 即通过」的单点谎绿口径。
    export_pass = export_gate.摘要是否通过(scan, gates)
    if export_pass is None:
        export_pass = all(bool(g["通过"]) for g in gates.values())
    export_pass = bool(export_pass)

    stats = scan.get("统计") or {}
    unresolved = compare_ticket.对读未收口集合(scan)
    fault_n = int(gates["进程异常"]["实际"])
    smuggle_n = int(gates["偷渡句"]["实际"])
    gap_actual = int(gates["异常缺口"]["实际"])
    ms = round(float(scan.get("耗时毫秒") or 0.0), 2)
    red_names = [name for name, g in gates.items() if not g["通过"]]

    if export_pass:
        conclusion = "结论：整包通过（收口灯各门同轮全绿，对读未收口集合为空）"
    else:
        conclusion = (
            f"结论：整包未通过（红门：{'、'.join(red_names)}；任一门红摘要不得写通过）"
        )

    lines = [
        "证阶 · 收口摘要",
        f"时间：{time_str()}",
        conclusion,
        f"已收口：{stats.get('已收口')}",
        f"未收口：{stats.get('未收口')}（其中期望否的底座卡点 {stats.get('卡点应留')} 条为刻意保留）",
        f"异常退出：{fault_n}（进程异常门，上限 0）",
        f"偷渡：{smuggle_n}（偷渡句门，上限 0）",
        f"异常缺口：{gap_actual}（异常缺口门，上限 0；含对读同票撕裂计数）",
        f"耗时：{ms} ms（收口耗时门，上限 {CHECK_MS_LIMIT:g} ms = 8 秒）",
        f"快照指纹：{compare_ticket.快照指纹(scan)}",
        "收口灯各门：",
    ]
    for name, g in gates.items():
        flag = "过" if g["通过"] else "未过"
        actual = g.get("实际", g.get("实际毫秒"))
        limit = g.get("上限", g.get("上限毫秒"))
        lines.append(f"- {name}：{flag}（实际 {actual} / 上限 {limit}）")
    if scan.get("异常条目"):
        lines.append("异常条目（失败原值）：" + "、".join(scan["异常条目"]))
    lines.append(f"对读未收口集合（期望收口=是而实得未收口，共 {len(unresolved)} 条）：")
    if unresolved:
        for r in unresolved:
            lines.append(
                f"- 〔{r['包编号']}〕{r['标题']} · 实得 {r['状态']} · 期望{r['期望收口']}"
            )
    else:
        lines.append("- 无：期望收口条目已全部收口（「期望否（卡点）」条目不计入本集合）")
    for note in export_gate.备注行(scan, gates):
        lines.append(note)
    lines.append("条目对读全表：")
    for r in scan.get("条目") or []:
        lines.append(f"- 〔{r['包编号']}〕{r['标题']} · {r['状态']} · 期望{r['期望收口']}")
    text = "\n".join(lines)
    return {
        "标题": "收口摘要",
        "正文": text,
        "行": [{"内容": ln} for ln in lines],
        "整包通过": export_pass,
        "结论": "通过" if export_pass else "未通过",
        "门槛全绿": all(bool(g["通过"]) for g in gates.values()),
        "红门": red_names,
        "快照指纹": compare_ticket.快照指纹(scan),
        "时间戳": datetime.now().astimezone().isoformat(timespec="microseconds"),
        "核心字段": {
            "异常退出": {
                "值": fault_n,
                "上限": 0,
                "门": "进程异常",
                "通过": bool(gates["进程异常"]["通过"]),
            },
            "偷渡": {
                "值": smuggle_n,
                "上限": 0,
                "门": "偷渡句",
                "通过": bool(gates["偷渡句"]["通过"]),
            },
            "异常缺口": {
                "值": gap_actual,
                "上限": 0,
                "门": "异常缺口",
                "通过": bool(gates["异常缺口"]["通过"]),
                "对读未收口条数": len(unresolved),
            },
            "耗时": {
                "值": ms,
                "毫秒": ms,
                "上限毫秒": CHECK_MS_LIMIT,
                "上限秒": CHECK_MS_LIMIT / 1000,
                "门": "收口耗时",
                "通过": bool(gates["收口耗时"]["通过"]),
            },
        },
        "对读未收口集合": unresolved,
        "门槛": gates,
    }


def time_str() -> str:
    # 毫秒级时间行：多轮探测时保证相邻轮次时间戳可区分（前缀仍为秒级标准格式）
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
