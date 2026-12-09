# -*- coding: utf-8 -*-
"""对读栏与卡点台/导出同票。

接线后：
- 三通道（卡点台 / 对读栏 / 导出）默认同一世代，任何一轮收口都会经
  拨同票() 把三通道拨到该轮同一生成世代；
- 同票校验只在世代撕裂或快照为空时报撕裂；
- 对读未收口集合由同一次扫描快照派生：期望收口=是而实得非「已收口」
  的条目——红态摘要的叙述必须与该集合逐条一致。
"""
from __future__ import annotations

from typing import Any

# 三通道同票：初始即同世代，避免首次导出前的直调测试看到撕裂
_通道世代: dict[str, int] = {"卡点台": 1, "对读栏": 1, "导出": 1}
_同轮世代: int = 1


def 通道世代() -> dict[str, int]:
    return dict(_通道世代)


def 拨同票(世代: int | None = None) -> int:
    """把三通道拨到同一世代；不传世代时取单调递增的新一轮世代。"""
    global _同轮世代
    if 世代 is None:
        _同轮世代 += 1
        世代 = _同轮世代
    for k in list(_通道世代):
        _通道世代[k] = 世代
    return 世代


def 同票校验(scan: dict[str, Any]) -> list[str]:
    gens = set(_通道世代.values())
    if len(gens) > 1:
        return [f"台对读导出世代撕裂:{_通道世代}"]
    # 已同世代时，再核对快照非空
    if not (scan.get("条目") or []):
        return ["同票快照空"]
    return []


def 对读未收口集合(scan: dict[str, Any]) -> list[dict[str, Any]]:
    """期望收口集合与实得状态对拍后的未收口集合。

    口径：catalog 中「期望收口」为真（行内展示为「是」）的条目，
    若扫描实得不是「已收口」（未收口 / 未找到），即为对读未收口。
    「期望否（卡点）」的底座卡点不在此集合内——它们是刻意保留的。
    """
    out: list[dict[str, Any]] = []
    for r in scan.get("条目") or []:
        if r.get("期望收口") == "是" and r.get("状态") != "已收口":
            out.append(
                {
                    "包编号": r.get("包编号"),
                    "标题": r.get("标题"),
                    "角色": r.get("角色"),
                    "状态": r.get("状态"),
                    "期望收口": r.get("期望收口"),
                }
            )
    return out


def 快照指纹(scan: dict[str, Any]) -> str:
    rows = scan.get("条目") or []
    parts = [f"{r.get('标题')}={r.get('状态')}" for r in rows]
    return "|".join(parts)
