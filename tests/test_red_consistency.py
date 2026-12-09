# -*- coding: utf-8 -*-
"""验收回归：

- 耗时上限固定 8000ms（八秒），改大上限不得把缺口/偷渡红态救成绿；
- 红态摘要结论必须与收口灯、对读未收口集合同轮一致并带失败原值；
- 修复后的规范证明库在扫描轴下各门全绿，且字段齐全。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import main  # noqa: E402
from app.modules import 对读票, 导出闸  # noqa: E402
from app.scanner import ProofWorkspace  # noqa: E402


def _red_smuggle_scan() -> dict:
    return {
        "条目": [
            {
                "包编号": "P02",
                "标题": "某已收口条",
                "角色": "主条目",
                "状态": "已收口",
                "期望收口": "是",
            }
        ],
        "统计": {"已收口": 1, "未收口": 0, "偷渡句": 1, "未找到": 0, "卡点应留": 0},
        "异常条目": [],
        "耗时毫秒": 12.5,
    }


def test_eight_second_cap_remains_8000ms():
    # 禁止改上限数字假绿：代码默认与 compose 环境变量都必须是 8000
    assert main.CHECK_MS_LIMIT == 8000.0


def test_raising_duration_limit_cannot_rescue_red(monkeypatch: pytest.MonkeyPatch):
    scan = _red_smuggle_scan()
    # 负例动作：把耗时上限改成天文数字，试图让红变绿
    monkeypatch.setattr(main, "CHECK_MS_LIMIT", 10**9)
    gates = main._gates({"扫描": scan, "耗时毫秒": 12.5, "进程异常合计": 0})
    assert gates["收口耗时"]["通过"] is True  # 耗时门确实被放宽
    assert gates["偷渡句"]["通过"] is False  # 但偷渡门仍红，原值 1
    assert gates["偷渡句"]["实际"] == 1
    assert 导出闸.摘要是否通过(scan, gates) is False  # 摘要不得写通过
    assert all(bool(g["通过"]) for g in gates.values()) is False


def test_red_gap_unresolved_set_matches_narrative():
    scan = {
        "条目": [
            {
                "包编号": "P04",
                "标题": "空表查找落空",
                "角色": "主条目",
                "状态": "未收口",
                "期望收口": "是",
            },
            {
                "包编号": "P02",
                "标题": "反转对合卡点",
                "角色": "主条目",
                "状态": "未收口",
                "期望收口": "否（卡点）",
            },
        ],
        "统计": {"已收口": 0, "未收口": 2, "偷渡句": 0, "未找到": 0, "卡点应留": 1},
        "异常条目": ["空表查找落空"],
        "耗时毫秒": 8.0,
    }
    unresolved = 对读票.对读未收口集合(scan)
    assert [r["标题"] for r in unresolved] == ["空表查找落空"]  # 期望否卡点不计入
    gates = main._gates({"扫描": scan, "耗时毫秒": 8.0, "进程异常合计": 0})
    assert gates["异常缺口"]["通过"] is False
    assert gates["异常缺口"]["实际"] == 1  # 失败原值
    assert 导出闸.摘要是否通过(scan, gates) is False
    notes = 导出闸.备注行(scan, gates)
    assert any("空表查找落空" in n for n in notes)
    assert any("红门原值" in n for n in notes)


def test_canonical_workspace_is_all_green_after_gap_closed():
    ws = ProofWorkspace(ROOT / "proofs")
    scan = ws.full_scan()
    assert scan["统计"]["偷渡句"] == 0
    assert scan["异常条目"] == []
    assert scan["邻包违规"] == []
    gates = main._gates(
        {"扫描": scan, "耗时毫秒": scan["耗时毫秒"], "进程异常合计": 0}
    )
    red = [name for name, g in gates.items() if not g["通过"]]
    assert red == [], f"规范基线应全绿，红门={red}，异常条目={scan['异常条目']}"
    assert 导出闸.摘要是否通过(scan, gates) is True
    assert gates["收口耗时"]["实际毫秒"] <= 8000


def test_channels_unified_after_gate_computation():
    scan = _red_smuggle_scan()
    main._gates({"扫描": scan, "耗时毫秒": 1.0, "进程异常合计": 0})
    assert len(set(对读票.通道世代().values())) == 1
