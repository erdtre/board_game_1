"""多边形几何小工具：给编辑器用。

为什么几何不参与游戏规则
------------------------
引擎只认"格子 id + 邻接表"，从不看坐标。所以手绘的地图**允许留缝、允许轻微重叠**，
只影响点选（后画的在上层），不会让规则出错。这对手绘很重要：
要贴着河岸描一条窄长的行省，强行严丝合缝反而画不出来。

这里只解决两件事：
1. 点到线段的距离（判断两个多边形挨得多近）；
2. 由"挨得够近"推出邻接表——手绘的格子几乎不可能共享顶点。
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

__all__ = ["point_segment_distance", "polygons_gap", "compute_neighbors"]

Point = tuple[float, float]


def point_segment_distance(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    """点 p 到线段 ab 的最短距离。"""
    px, py = float(p[0]), float(p[1])
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def polygons_gap(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> float:
    """两个多边形的边界最短距离（只比边界，不比内部）。"""
    if len(a) < 2 or len(b) < 2:
        return float("inf")
    best = float("inf")
    for poly_a, poly_b in ((a, b), (b, a)):
        n = len(poly_a)
        for i in range(n):
            p = poly_a[i]
            q = poly_a[(i + 1) % n]
            for r in poly_b:
                d = point_segment_distance(r, p, q)
                if d < best:
                    best = d
    return best


def compute_neighbors(cells: Iterable[dict[str, Any]], tol: float = 8.0) -> dict[str, list[str]]:
    """由多边形距离推出邻接表。

    两个格的边界距离 <= tol 就算相邻。阈值给得宽一点（默认 8 像素），
    因为手绘时两格之间常留一条细缝，那是画法问题，不是"隔着一堵墙"。
    """
    items = [{ "id": c["id"], "polygon": c.get("polygon", []) } for c in cells]
    out: dict[str, list[str]] = {item["id"]: [] for item in items}
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            if polygons_gap(a["polygon"], b["polygon"]) <= tol:
                out[a["id"]].append(b["id"])
                out[b["id"]].append(a["id"])
    return out


# --------------------------------------------------------------------------- #
# 距离与"米"
# --------------------------------------------------------------------------- #

# 地图坐标是像素级的。约定 1 米 = 100 像素：这样相邻两格的中心大约相距 1.5 米，
# 近战半径 1.5 米刚好够得着邻格。**这是唯一需要按地图尺度调整的常数。**
PIXELS_PER_METER = 100.0

# 两个单位中心的最小间距（米）：再近就算重叠。
# 放在这里而不是 actions.py，是因为 `summon.spawn()` 也要用它，而 summon 不能
# 反过来 import actions（actions → effects → summon 会成环）。
MIN_UNIT_GAP = 0.7


def distance(a, b) -> float:
    """两点的直线距离（地图单位 / 像素）。"""
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def meters(px: float) -> float:
    """像素 → 米。"""
    return px / PIXELS_PER_METER

def unit_xy(board, unit) -> tuple[float, float] | None:
    """单位的连续坐标（米）。

    优先用自己的 `pos`；没有就退回所在格的中心。这是"位置"的唯一出口，
    别处不要再自己算，否则迟早有两套坐标说法。
    """
    pos = getattr(unit, "pos", None)
    if pos is not None:
        return (float(pos[0]), float(pos[1]))
    cell_id = getattr(unit, "cell", None)
    if cell_id is None:
        return None
    center = board.cell(cell_id).center
    return (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)


def cell_xy(board, cell_id: str) -> tuple[float, float]:
    """某一格的中心坐标（米）。"""
    center = board.cell(cell_id).center
    return (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)