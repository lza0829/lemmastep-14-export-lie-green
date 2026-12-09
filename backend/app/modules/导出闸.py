# -*- coding: utf-8 -*-
"""导出摘要闸：摘要通过结论必须与本轮收口灯各门同真假。

接线契约（与 tests/test_surface_forced.py 及验收规格一致）：
- 摘要是否通过(scan, gates) 只认本轮由同一 scan 算出的收口灯：
  任一门 ``通过`` 为假，摘要结论必须为 False；各门全绿才为 True。
- 调用时经对读票.拨同票() 把卡点台/对读栏/导出三通道拨到同轮世代，
  保证收口灯、对读栏、导出摘要同轮同票。
- 备注行输出红门失败原值与对读未收口集合，供摘要显式写明未通过依据，
  不允许只改文案而不改结论接线。
"""
from __future__ import annotations

from typing import Any

from . import 对读票


def 摘要是否通过(scan: dict[str, Any], gates: dict[str, Any]) -> bool:
    # 同轮拨票：三通道必须共享本轮世代（副作用同时满足同票校验前提）
    对读票.拨同票()
    if not gates:
        return False
    return all(bool(g.get("通过")) for g in gates.values())


def 红门明细(gates: dict[str, Any]) -> list[dict[str, Any]]:
    """返回本轮所有红门及其失败原值（实际值 / 上限）。"""
    rows: list[dict[str, Any]] = []
    for name, g in gates.items():
        if not g.get("通过"):
            actual = g.get("实际", g.get("实际毫秒"))
            limit = g.get("上限", g.get("上限毫秒"))
            rows.append(
                {
                    "门": name,
                    "实际": actual,
                    "上限": limit,
                    "说明": g.get("说明", ""),
                }
            )
    return rows


def 备注行(scan: dict[str, Any], gates: dict[str, Any] | None = None) -> list[str]:
    """摘要尾部的机器可读叙述：红门原值 + 对读未收口集合。"""
    notes: list[str] = []
    if gates:
        for row in 红门明细(gates):
            notes.append(
                f"红门原值：{row['门']} 实际={row['实际']}（上限={row['上限']}）未通过"
            )
    unresolved = 对读票.对读未收口集合(scan)
    if unresolved:
        names = "、".join(
            f"〔{r['包编号']}〕{r['标题']}（实得{r['状态']}）" for r in unresolved
        )
        notes.append(f"对读未收口集合（{len(unresolved)} 条）：{names}")
    elif gates is not None:
        notes.append("对读未收口集合：空（期望收口条目全部已收口；保留卡点不计入）")
    return notes
