#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""五轮验收驱动：同轮收口灯 / 对读栏 / 导出摘要三面对齐，并留下四份摘要制品。

协议（与任务规格逐条对应）：
- 共 5 轮，顺序计划：R1 先扫描再导出（红·偷渡）、R2 先导出再扫描（红·异常缺口/对读未收口）、
  R3 先扫描再导出（绿）、R4 先导出再扫描（绿）、R5 先扫描再导出（绿补轮）。
  → 「先导出再扫描」2 轮、「先扫描再导出」3 轮，两种顺序都做同轮一致性校验。
- 红态造法均为单包、可逆、带触动包声明：
  R1 在 P03 TreeStep.lean 注入 1 行 axiom 偷渡标记（不改任何条目状态）；
  R2 在 P04 MapStep.lean 把已收口条目 lookup_nil 的 `:= rfl` 改成 `by sorry`
  （使「空表查找落空」进入对读未收口集合）。
- 每轮记录 /api/status 班况扫描次数轮前/轮后，断言严格上升。
- 产出恰好四份摘要制品：红态摘要-01/02、绿态摘要-01/02，时间戳采集自各轮真实时刻，
  断言严格递增、互不混用；每份含 异常退出/偷渡/异常缺口/耗时 字段与同轮三面数据。
- 造红前后对照基线已收口集合：除被触动包的指定目标外，邻包已收口集合不得丢失/改写；
  扰动在每轮结束立即还原，进程结束前再兜底还原两个证明文件。

退出码：0 全部断言通过；1 有一致性/制品断言失败；3 服务不可用。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ART_DIR = ROOT / "acceptance"
TREE_FILE = ROOT / "proofs" / "Lemmastep" / "TreeStep.lean"  # P03
MAP_FILE = ROOT / "proofs" / "Lemmastep" / "MapStep.lean"  # P04

SMUGGLE_LINE = "axiom 验收造红偷渡标记 : True"
SMUGGLE_BLOCK = (
    "\n-- 验收造红临时标记（acceptance_five_rounds 注入，本轮结束自动还原）\n"
    + SMUGGLE_LINE
    + "\n"
)
SMUGGLE_ANCHOR = "end Lemmastep.TreeStep"

GAP_OLD = "lookup (β := β) k ([] : Assoc α β) = none := rfl"
GAP_NEW = "lookup (β := β) k ([] : Assoc α β) = none := by\n  sorry"

REQUIRED_CORE_KEYS = ["异常退出", "偷渡", "异常缺口", "耗时"]


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def log(msg: str) -> None:
    print(f"[accept] {msg}", flush=True)


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(
        self,
        path: str,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        timeout: int = 300,
    ) -> dict[str, Any]:
        data = None
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def health(self) -> bool:
        try:
            return bool(self.call("/api/health", timeout=10))
        except Exception:  # noqa: BLE001
            return False


def sealed_map(scan: dict[str, Any]) -> dict[str, str]:
    """标题 -> 包编号，仅已收口条目。"""
    return {
        str(r.get("标题")): str(r.get("包编号"))
        for r in scan.get("条目") or []
        if r.get("状态") == "已收口"
    }


def expected_open_set(scan: dict[str, Any]) -> list[dict[str, Any]]:
    """独立从对读全表派生：期望收口=是 但实得非已收口。"""
    out = []
    for r in scan.get("条目") or []:
        if r.get("期望收口") == "是" and r.get("状态") != "已收口":
            out.append(
                {
                    "包编号": r.get("包编号"),
                    "标题": r.get("标题"),
                    "状态": r.get("状态"),
                    "期望收口": r.get("期望收口"),
                }
            )
    return out


class Perturbation:
    def __init__(self) -> None:
        self.originals: dict[Path, str] = {
            TREE_FILE: TREE_FILE.read_text(encoding="utf-8"),
            MAP_FILE: MAP_FILE.read_text(encoding="utf-8"),
        }
        self.active: str | None = None

    def sha(self, p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]

    def apply(self, kind: str | None) -> None:
        if kind is None:
            return
        if kind == "smuggle":
            txt = self.originals[TREE_FILE]
            assert SMUGGLE_LINE not in txt, "TreeStep 已含造红标记，拒绝重复注入"
            assert SMUGGLE_ANCHOR in txt
            TREE_FILE.write_text(
                txt.replace(SMUGGLE_ANCHOR, SMUGGLE_BLOCK + SMUGGLE_ANCHOR, 1),
                encoding="utf-8",
            )
        elif kind == "gap":
            txt = self.originals[MAP_FILE]
            assert GAP_OLD in txt and GAP_NEW not in txt, "MapStep 目标锚点不符"
            MAP_FILE.write_text(txt.replace(GAP_OLD, GAP_NEW, 1), encoding="utf-8")
        else:
            raise ValueError(f"未知造红方式 {kind}")
        self.active = kind
        log(f"已注入造红扰动：{kind}（{TREE_FILE.name if kind=='smuggle' else MAP_FILE.name}）")

    def restore(self, kind: str | None) -> None:
        if kind is None:
            return
        p = TREE_FILE if kind == "smuggle" else MAP_FILE
        p.write_text(self.originals[p], encoding="utf-8")
        self.active = None
        log(f"已还原扰动文件：{p.name} sha={self.sha(p)}")

    def restore_all(self) -> None:
        for p, txt in self.originals.items():
            if p.read_text(encoding="utf-8") != txt:
                p.write_text(txt, encoding="utf-8")
        self.active = None

    def canonical_ok(self) -> bool:
        return all(p.read_text(encoding="utf-8") == txt for p, txt in self.originals.items())


def wait_health(client: Client, seconds: int = 40) -> None:
    t0 = time.time()
    while time.time() - t0 < seconds:
        if client.health():
            return
        time.sleep(0.5)
    raise RuntimeError(f"服务在 {seconds}s 内未就绪：{client.base}")


def spawn_server(base: str) -> subprocess.Popen | None:
    parsed = urllib.parse.urlparse(base)
    port = parsed.port or 13010
    ART_DIR.mkdir(parents=True, exist_ok=True)
    log_path = open(ART_DIR / "uvicorn-runner.log", "wb")  # noqa: SIM115
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(ROOT / "backend"),
        env={**os.environ, "证明目录": str(ROOT / "proofs")},
        stdout=log_path,
        stderr=subprocess.STDOUT,
    )
    return proc


PLAN: list[dict[str, Any]] = [
    {
        "轮": 1,
        "顺序": "check-export",
        "顺序中文": "先扫描再导出",
        "角色": "红态",
        "序号": 1,
        "造红": "smuggle",
        "触动包": "P03",
        "状态叙述": "红态①：P03 双枝树阶注入 axiom 偷渡标记 1 句，偷渡门原值=1",
    },
    {
        "轮": 2,
        "顺序": "export-check",
        "顺序中文": "先导出再扫描",
        "角色": "红态",
        "序号": 2,
        "造红": "gap",
        "触动包": "P04",
        "状态叙述": "红态②：P04 键值阶 lookup_nil 被注入 sorry，对读未收口集合=空表查找落空",
    },
    {
        "轮": 3,
        "顺序": "check-export",
        "顺序中文": "先扫描再导出",
        "角色": "绿态",
        "序号": 1,
        "造红": None,
        "触动包": None,
        "状态叙述": "绿态①：造红已还原，规范证明库同轮各门全绿",
    },
    {
        "轮": 4,
        "顺序": "export-check",
        "顺序中文": "先导出再扫描",
        "角色": "绿态",
        "序号": 2,
        "造红": None,
        "触动包": None,
        "状态叙述": "绿态②：规范证明库全绿，换「先导出再扫描」顺序复验",
    },
    {
        "轮": 5,
        "顺序": "check-export",
        "顺序中文": "先扫描再导出",
        "角色": None,
        "序号": None,
        "造红": None,
        "触动包": None,
        "状态叙述": "第五轮补轮：绿态，复核计数持续上升与两种顺序覆盖",
    },
]


def execute_round(client: Client, plan: dict[str, Any]) -> dict[str, Any]:
    touch = plan["触动包"]
    touch_body = {"触动包": touch} if touch else {}
    touch_query = (
        "?" + urllib.parse.urlencode({"触动包": touch}, encoding="utf-8") if touch else ""
    )

    before = client.call("/api/status")
    before_count = int(before.get("扫描次数") or 0)

    check: dict[str, Any] | None = None
    export: dict[str, Any] | None = None
    if plan["顺序"] == "check-export":
        check = client.call("/api/check/run", "POST", touch_body)
        export = client.call(f"/api/export/summary{touch_query}")
    else:
        export = client.call(f"/api/export/summary{touch_query}")
        check = client.call("/api/check/run", "POST", touch_body)

    after = client.call("/api/status")
    after_count = int(after.get("扫描次数") or 0)
    ts = now_iso()

    assert check is not None and export is not None
    gates = check.get("门槛") or {}
    gate_all = all(bool(g.get("通过")) for g in gates.values())
    exp_pass = bool(export.get("整包通过"))
    channels = check.get("对读通道") or {}

    return {
        "轮": plan["轮"],
        "顺序": plan["顺序"],
        "顺序中文": plan["顺序中文"],
        "角色": plan["角色"],
        "序号": plan["序号"],
        "状态叙述": plan["状态叙述"],
        "造红": plan["造红"],
        "触动包": touch,
        "时间戳": ts,
        "班况": {"轮前扫描次数": before_count, "轮后扫描次数": after_count, "增量": after_count - before_count},
        "check": check,
        "export": export,
        "gate_all": gate_all,
        "exp_pass": exp_pass,
        "通道": channels,
        "check_unresolved": expected_open_set(check.get("扫描") or {}),
        "export_unresolved": export.get("对读未收口集合") or [],
        "check_sealed": sealed_map(check.get("扫描") or {}),
    }


def check_round_invariants(rec: dict[str, Any], errors: list[str]) -> None:
    r = rec["轮"]
    # 1) 对读通道三通道同世代
    ch_vals = set((rec["通道"] or {}).values())
    if len(ch_vals) != 1:
        errors.append(f"R{r}: 对读通道撕裂 {rec['通道']}")
    # 2) 收口灯全绿结论 与 导出通过结论 同轮一致
    if rec["gate_all"] != rec["exp_pass"]:
        errors.append(
            f"R{r}: 门导出撕裂 gate_all={rec['gate_all']} export_pass={rec['exp_pass']}"
        )
    exp = rec["export"]
    if bool(exp.get("门槛全绿")) != rec["exp_pass"]:
        errors.append(f"R{r}: 导出响应 门槛全绿 与 整包通过 不自洽")
    exp_gates = exp.get("门槛") or {}
    if exp_gates and all(bool(g.get("通过")) for g in exp_gates.values()) != rec["exp_pass"]:
        errors.append(f"R{r}: 导出自带门槛与整包通过不一致")
    # 2b) 同一轮内 check（收口灯面）与 export（导出摘要面）是两次同状态扫描：
    # 逐门通过结论、红门集合、计数门失败原值必须一致；耗时为各次实测，只比结论。
    cg = rec["check"].get("门槛") or {}
    for name in set(cg) | set(exp_gates):
        c_pass = bool((cg.get(name) or {}).get("通过"))
        e_pass = bool((exp_gates.get(name) or {}).get("通过"))
        if c_pass != e_pass:
            errors.append(f"R{r}: 收口灯与导出门槛在门「{name}」结论撕裂（{c_pass} vs {e_pass}）")
    c_red = sorted(n for n, g in cg.items() if not g.get("通过"))
    e_red = sorted(n for n, g in exp_gates.items() if not g.get("通过"))
    if c_red != e_red:
        errors.append(f"R{r}: 收口灯红门集合 {c_red} 与导出红门 {e_red} 不一致")
    for name in ("进程异常", "偷渡句", "异常缺口"):
        cv = (cg.get(name) or {}).get("实际")
        ev = (exp_gates.get(name) or {}).get("实际")
        if cv != ev:
            errors.append(f"R{r}: 门「{name}」失败原值跨面不一致 收口灯={cv} 导出={ev}")
    # 3) 班况扫描次数每轮上升
    if rec["班况"]["增量"] <= 0:
        errors.append(f"R{r}: 班况扫描次数未上升 {rec['班况']}")
    # 4) 对读未收口集合：check 全表派生 vs 导出集合 vs 正文叙述 三者一致
    check_titles = [x["标题"] for x in rec["check_unresolved"]]
    exp_titles = [x.get("标题") for x in rec["export_unresolved"]]
    if check_titles != exp_titles:
        errors.append(
            f"R{r}: 对读未收口集合不一致 check={check_titles} export={exp_titles}"
        )
    body = exp.get("正文") or ""
    for title in check_titles:
        if title not in body:
            errors.append(f"R{r}: 红态/未收口标题「{title}」未出现在摘要正文叙述中")
    # 5) 必填字段齐全（耗时字段以 值 或 毫秒 给出数值）
    core = exp.get("核心字段") or {}
    for key in REQUIRED_CORE_KEYS:
        field = core.get(key)
        if not isinstance(field, dict) or not (
            "值" in field or "毫秒" in field
        ):
            errors.append(f"R{r}: 摘要缺少必填字段「{key}」")
    # 6) 红/绿语义
    if rec["角色"] == "红态":
        if rec["exp_pass"] is not False:
            errors.append(f"R{r}: 红态摘要却写通过")
        if exp.get("结论") != "未通过" or "整包未通过" not in body:
            errors.append(f"R{r}: 红态摘要未显式标注未通过")
        red_gates = exp.get("红门") or []
        if not red_gates:
            errors.append(f"R{r}: 红态但导出未列红门")
        # 红态必须带失败原值：任一红门行含「实际 <值> / 上限」
        if "红门原值" not in body and not any(
            f"（实际 {g.get('实际', g.get('实际毫秒'))} / 上限 {g.get('上限', g.get('上限毫秒'))}）" in body
            for name, g in (exp.get("门槛") or {}).items()
            if not g.get("通过")
        ):
            errors.append(f"R{r}: 红态摘要缺少失败原值")
    if rec["角色"] == "绿态":
        if rec["exp_pass"] is not True or not rec["gate_all"]:
            errors.append(f"R{r}: 绿态轮门/导出未全绿")
        if exp.get("结论") != "通过" or "整包通过" not in body:
            errors.append(f"R{r}: 绿态摘要结论不是通过")
        if check_titles:
            errors.append(f"R{r}: 绿态却存在对读未收口集合 {check_titles}")
        for key in ("异常退出", "偷渡", "异常缺口"):
            if int(core.get(key, {}).get("值", -1)) != 0:
                errors.append(f"R{r}: 绿态字段 {key} 非零：{core.get(key)}")
        if float(core.get("耗时", {}).get("毫秒", 10**9)) > 8000:
            errors.append(f"R{r}: 绿态耗时超过 8 秒上限")


def neighbor_report(rec: dict[str, Any], baseline: dict[str, str]) -> dict[str, Any]:
    """对照基线已收口集合，核算本轮丢失与邻包保全。"""
    cur = rec["check_sealed"]
    lost = {t: baseline[t] for t in baseline if t not in cur}
    touched = rec["触动包"]
    neighbor_lost = {t: p for t, p in lost.items() if p != touched}
    touched_lost = {t: p for t, p in lost.items() if p == touched}
    # 非触动包：逐包比较已收口标题集合
    neighbor_unchanged = True
    per_pack: dict[str, dict[str, int]] = {}
    for pack in sorted(set(baseline.values()) | set(cur.values())):
        base_titles = {t for t, p in baseline.items() if p == pack}
        cur_titles = {t for t, p in cur.items() if p == pack}
        per_pack[pack] = {"基线已收口": len(base_titles), "本轮已收口": len(cur_titles)}
        if pack != touched and base_titles != cur_titles:
            neighbor_unchanged = False
    return {
        "触动包": touched,
        "丢失标题": sorted(lost),
        "触动包内丢失": sorted(touched_lost),
        "邻包丢失": sorted(neighbor_lost),
        "邻包集合未被顺带改写": neighbor_unchanged and not neighbor_lost,
        "分包收口计数": per_pack,
    }


def same_round_alignment(rec: dict[str, Any]) -> dict[str, Any]:
    """核算同一轮内收口灯（/api/check/run）与导出摘要（/api/export/summary）
    两次同扰动状态扫描的对齐情况。

    两次调用各自实测耗时，故「收口耗时」只比通过结论；其余四门的通过结论、
    红门集合与计数门失败原值必须逐一对齐，对读未收口集合必须同标题。
    """
    cg = rec["check"].get("门槛") or {}
    eg = rec["export"].get("门槛") or {}
    per_gate: dict[str, Any] = {}
    for name in sorted(set(cg) | set(eg)):
        c, e = cg.get(name) or {}, eg.get(name) or {}
        per_gate[name] = {
            "收口灯通过": bool(c.get("通过")),
            "导出门槛通过": bool(e.get("通过")),
            "通过结论一致": bool(c.get("通过")) == bool(e.get("通过")),
            "收口灯实际": c.get("实际", c.get("实际毫秒")),
            "导出门槛实际": e.get("实际", e.get("实际毫秒")),
        }
    c_red = sorted(n for n, g in cg.items() if not g.get("通过"))
    e_red = sorted(n for n, g in eg.items() if not g.get("通过"))
    count_actuals: dict[str, Any] = {}
    for name in ("进程异常", "偷渡句", "异常缺口"):
        cv = (cg.get(name) or {}).get("实际")
        ev = (eg.get(name) or {}).get("实际")
        count_actuals[name] = {
            "收口灯实际": cv,
            "导出门槛实际": ev,
            "原值一致": cv == ev,
        }
    check_titles = [x["标题"] for x in rec["check_unresolved"]]
    export_titles = [x.get("标题") for x in rec["export_unresolved"]]
    verdict_aligned = all(v["通过结论一致"] for v in per_gate.values())
    counts_aligned = all(v["原值一致"] for v in count_actuals.values())
    set_aligned = check_titles == export_titles
    red_aligned = c_red == e_red
    return {
        "口径": "同一造红/还原状态轮内的两次完整扫描；耗时为各次扫描实测，仅比较通过结论",
        "逐门对照": per_gate,
        "各门通过结论一致": verdict_aligned,
        "红门集合_收口灯": c_red,
        "红门集合_导出摘要": e_red,
        "红门集合一致": red_aligned,
        "计数门失败原值对照": count_actuals,
        "计数门原值一致": counts_aligned,
        "对读未收口标题_检查轮派生": check_titles,
        "对读未收口标题_导出集合": export_titles,
        "对读集合一致": set_aligned,
        "总判定": bool(
            rec["gate_all"] == rec["exp_pass"]
            and verdict_aligned
            and red_aligned
            and counts_aligned
            and set_aligned
        ),
    }


def build_artifact(rec: dict[str, Any], neighbor: dict[str, Any]) -> dict[str, Any]:
    exp = rec["export"]
    core = exp.get("核心字段") or {}
    alignment = same_round_alignment(rec)
    return {
        "摘要类型": rec["角色"],
        "序号": rec["序号"],
        "时间戳": rec["时间戳"],
        "服务器摘要时间行": next(
            (
                ln.get("内容", "")
                for ln in exp.get("行") or []
                if str(ln.get("内容", "")).startswith("时间：")
            ),
            "",
        ),
        "轮次": rec["轮"],
        "执行顺序": rec["顺序中文"],
        "顺序键": rec["顺序"],
        "状态叙述": rec["状态叙述"],
        "造红方式": rec["造红"],
        "触动包": rec["触动包"],
        "结论": exp.get("结论"),
        "整包通过": rec["exp_pass"],
        "收口灯全绿": rec["gate_all"],
        "红门": exp.get("红门"),
        "必填字段": {
            "异常退出": core.get("异常退出"),
            "偷渡": core.get("偷渡"),
            "异常缺口": core.get("异常缺口"),
            "耗时": core.get("耗时"),
        },
        "对读未收口集合": rec["export_unresolved"],
        "对读通道世代": rec["通道"],
        "对读栏": {
            "通道世代": rec["通道"],
            "统计": (rec["check"].get("扫描") or {}).get("统计"),
            "条目": (rec["check"].get("扫描") or {}).get("条目"),
            "对读未收口集合": rec["check_unresolved"],
        },
        "班况扫描次数": rec["班况"],
        "邻包保全对照": neighbor,
        "收口灯": rec["check"].get("门槛"),
        "导出摘要正文": exp.get("正文"),
        "同轮一致性": alignment,
        "导出响应": {
            k: exp.get(k)
            for k in (
                "标题",
                "正文",
                "整包通过",
                "结论",
                "门槛全绿",
                "红门",
                "快照指纹",
                "时间戳",
                "核心字段",
                "对读未收口集合",
                "门槛",
            )
        },
        "同轮三面齐备": {
            "收口灯": bool(rec["check"].get("门槛")),
            "对读栏": bool((rec["check"].get("扫描") or {}).get("条目")),
            "导出摘要": bool(exp.get("正文")),
            "结论同轮一致": rec["gate_all"] == rec["exp_pass"],
            "逐门结论一致": alignment["各门通过结论一致"],
            "红门集合一致": alignment["红门集合一致"],
            "对读集合一致": alignment["对读集合一致"],
            "全部齐备且对齐": all(
                (
                    bool(rec["check"].get("门槛")),
                    bool((rec["check"].get("扫描") or {}).get("条目")),
                    bool(exp.get("正文")),
                    rec["gate_all"] == rec["exp_pass"],
                    alignment["总判定"],
                )
            ),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("验收服务", "http://127.0.0.1:13010"))
    ap.add_argument("--ensure-server", action="store_true", help="服务不在时用本解释器拉起 uvicorn")
    args = ap.parse_args()

    ART_DIR.mkdir(parents=True, exist_ok=True)
    client = Client(args.base)
    proc = None
    if not client.health():
        if not args.ensure_server:
            print(
                f"[accept] 服务不可用：{args.base}。请先启动 backend uvicorn（端口 13010），"
                "或加 --ensure-server 由本脚本拉起。",
                file=sys.stderr,
            )
            return 3
        log("服务未就绪，尝试拉起 uvicorn …")
        proc = spawn_server(args.base)
        try:
            wait_health(client)
        except Exception as ex:  # noqa: BLE001
            log(f"拉起服务失败：{ex}")
            return 3

    pert = Perturbation()
    errors: list[str] = []
    records: list[dict[str, Any]] = []
    artifact_meta: list[dict[str, Any]] = []
    artifact_paths: list[Path] = []
    timestamps: list[datetime] = []

    try:
        wait_health(client)
        # 基线暖轮：规范库必须全绿，并取得基线已收口集合
        warm = client.call("/api/check/run", "POST", {})
        warm_gates = warm.get("门槛") or {}
        warm_all_green = all(bool(g.get("通过")) for g in warm_gates.values())
        if not warm_all_green:
            errors.append(f"暖轮基线非全绿：{ {k: v.get('通过') for k,v in warm_gates.items()} }")
        baseline = sealed_map(warm.get("扫描") or {})
        log(f"基线已收口集合 {len(baseline)} 条；暖轮全绿={warm_all_green}")

        for plan in PLAN:
            rec: dict[str, Any] | None = None
            neighbor: dict[str, Any] = {}
            try:
                pert.apply(plan["造红"])
                rec = execute_round(client, plan)
                neighbor = neighbor_report(rec, baseline)
                check_round_invariants(rec, errors)
                # 邻包保全硬断言（红②允许 P04 内指定目标丢失，其余一律不许）
                if plan["轮"] == 1:
                    if neighbor["丢失标题"] != []:
                        errors.append(f"R1 偷渡造红不应改变条目收口集合：{neighbor['丢失标题']}")
                if plan["轮"] == 2:
                    if neighbor["触动包内丢失"] != ["空表查找落空"]:
                        errors.append(
                            f"R2 应仅丢失 P04 的「空表查找落空」，实际 {neighbor['触动包内丢失']}"
                        )
                if not neighbor["邻包集合未被顺带改写"]:
                    errors.append(f"R{plan['轮']}: 邻包已收口集合被改写：{neighbor['邻包丢失']}")
                if plan["角色"]:
                    art = build_artifact(rec, neighbor)
                    fname = f"{plan['角色']}摘要-{plan['序号']:02d}.json"
                    path = ART_DIR / fname
                    path.write_text(json.dumps(art, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    artifact_paths.append(path)
                    timestamps.append(datetime.fromisoformat(art["时间戳"]))
                    artifact_meta.append(
                        {
                            "文件": str(path.relative_to(ROOT)),
                            "摘要类型": art["摘要类型"],
                            "序号": art["序号"],
                            "时间戳": art["时间戳"],
                            "结论": art["结论"],
                            "整包通过": art["整包通过"],
                            "顺序": art["执行顺序"],
                            "必填字段": art["必填字段"],
                            "对读未收口集合": [x["标题"] for x in art["对读未收口集合"]],
                            "邻包保全": neighbor["邻包集合未被顺带改写"],
                        }
                    )
                    log(
                        f"R{plan['轮']} {plan['角色']}{plan['序号']} -> {fname} "
                        f"结论={art['结论']} 顺序={plan['顺序中文']} 班况增量={rec['班况']['增量']}"
                    )
                else:
                    log(
                        f"R{plan['轮']} 补轮 结论={'通过' if rec['exp_pass'] else '未通过'} "
                        f"顺序={plan['顺序中文']} 班况增量={rec['班况']['增量']}"
                    )
                records.append(
                    {
                        "轮": rec["轮"],
                        "顺序": rec["顺序"],
                        "顺序中文": rec["顺序中文"],
                        "角色": rec["角色"],
                        "时间戳": rec["时间戳"],
                        "gate_all": rec["gate_all"],
                        "export_pass": rec["exp_pass"],
                        "通道世代": rec["通道"],
                        "班况": rec["班况"],
                        "对读未收口": [x["标题"] for x in rec["check_unresolved"]],
                        "邻包保全": neighbor,
                        "红门": rec["export"].get("红门"),
                    }
                )
                print(
                    json.dumps(
                        {
                            "轮": rec["轮"],
                            "顺序": rec["顺序"],
                            "门全绿": rec["gate_all"],
                            "导出通过": rec["exp_pass"],
                            "扫描次数增量": rec["班况"]["增量"],
                            "时间": rec["时间戳"],
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            finally:
                if plan["造红"]:
                    pert.restore(plan["造红"])

        # 还原核验 + 最终班况异常计数
        if not pert.canonical_ok():
            errors.append("扰动文件未能还原到原始内容")
        final_status = client.call("/api/status")
        final_faults = int(final_status.get("进程异常") or 0)
        if final_faults != 0:
            errors.append(f"班况异常（进程异常）计数非零：{final_faults}")

        # 四份制品时间戳严格递增且互不相同
        strict_inc = all(timestamps[i] < timestamps[i + 1] for i in range(len(timestamps) - 1))
        unique_ts = len({t.isoformat() for t in timestamps}) == len(timestamps)
        if len(artifact_paths) != 4:
            errors.append(f"摘要制品应为 4 份，实际 {len(artifact_paths)}")
        if not strict_inc:
            errors.append(f"四份摘要时间戳未严格递增：{[t.isoformat() for t in timestamps]}")
        if not unique_ts:
            errors.append("四份摘要时间戳存在混用/重复")
        roles = [m["摘要类型"] for m in artifact_meta]
        if roles.count("红态") < 2 or roles.count("绿态") < 2:
            errors.append(f"红态/绿态份数不足：{roles}")

        order_counts = {
            "先扫描再导出": sum(1 for p in PLAN if p["顺序"] == "check-export"),
            "先导出再扫描": sum(1 for p in PLAN if p["顺序"] == "export-check"),
        }
        if order_counts["先导出再扫描"] < 2 or order_counts["先扫描再导出"] < 2:
            errors.append(f"两种顺序覆盖不足：{order_counts}")
        scan_rises = all(r["班况"]["增量"] > 0 for r in records)
        if not scan_rises:
            errors.append("存在轮次班况扫描次数未上升")

        try:
            git_status = subprocess.run(
                ["git", "-C", str(ROOT), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
        except Exception as ex:  # noqa: BLE001
            git_status = f"git status 不可用: {ex}"

        manifest = {
            "生成时间": now_iso(),
            "服务": args.base,
            "耗时上限毫秒": 8000,
            "耗时上限说明": "上限固定 8 秒；负例测试证明改大上限不能把缺口/偷渡红态救绿",
            "顺序覆盖": order_counts,
            "每轮班况扫描次数均上升": scan_rises,
            "最终班况进程异常计数": final_faults,
            "四份时间戳严格递增": strict_inc and unique_ts,
            "摘要制品": artifact_meta,
            "五轮记录": records,
            "证明库git状态": git_status,
            "全部校验通过": not errors,
            "错误": errors,
        }
        (ART_DIR / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        with (ART_DIR / "五轮记录.jsonl").open("w", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        log(f"制品目录：{ART_DIR}")
        log(f"时间戳序列：{[t.isoformat() for t in timestamps]}")
        log(f"顺序覆盖：{order_counts}；最终进程异常={final_faults}")
        if errors:
            log("验收存在失败项：")
            for e in errors:
                log("  ✗ " + e)
            return 1
        log("ACCEPTANCE OK：五轮三面对齐，红/绿摘要各两份且时间戳严格递增，邻包集合未被改写。")
        return 0
    finally:
        pert.restore_all()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
