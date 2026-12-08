"""棋盘：不定形图结构。

设计依据 docs/01-framework.md §3、docs/03-domain-model.md §2。

核心约定
--------
1. 棋盘是**无向图**，不是正方形网格。格 = 节点，相邻 = 有边。
2. **没有"墙"**：两个格之间没有边，就是走不过去。所以"阻挡"不需要单独的数据。
3. 距离 = 最短路径步数（BFS）。**不可达返回 None**，不是 -1 也不是 inf。
4. 邻接必须双向。JSON 里只写一侧也可以，载入时自动补全另一侧。
5. 本模块只负责"地形"，不含任何游戏规则：不吃伤害、不判失能、不管谁站在哪。

坐标只用于绘制：`polygon` 是 SVG 里的多边形顶点，`center` 是棋子摆放点。
两者缺一时可从另一个推出（质心按顶点算术平均，够用，不追求面积质心）。
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

__all__ = ["BoardError", "Cell", "Board", "load_board"]

Point = tuple[float, float]


class BoardError(ValueError):
    """棋盘数据非法（重复 id、悬空邻居、多边形不足三点等）。"""


@dataclass(slots=True)
class Cell:
    """棋盘上的一个格（行省）。"""

    id: str
    label: str = ""
    polygon: list[Point] = field(default_factory=list)
    center: Point = (0.0, 0.0)
    neighbors: list[str] = field(default_factory=list)
    # 旧写法：这一格的固有地块标签（"泥泞"）。2026-12-08 起改用 `tiles`，
    # 这个字段只为兼容老地图保留，读到也不会再生成地块。
    tags: list[str] = field(default_factory=list)
    # 这一格上站着哪些**地块单位**（模板 id，如 "mud_tile"）。开局按它生成单位。
    tiles: list[str] = field(default_factory=list)
    # 地形类型 id（grass/river/...），纯展示用：决定格子底色
    terrain_type: str = ""

    def centroid(self) -> Point:
        """顶点算术平均。没有多边形时返回已有 center。"""
        if not self.polygon:
            return self.center
        n = len(self.polygon)
        return (
            sum(p[0] for p in self.polygon) / n,
            sum(p[1] for p in self.polygon) / n,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "polygon": [list(p) for p in self.polygon],
            "center": list(self.center),
            "neighbors": list(self.neighbors),
            "tags": list(self.tags),
            "tiles": list(self.tiles),
            "terrain_type": self.terrain_type,
        }


@dataclass(slots=True)
class Board:
    """一张棋盘地图。构造时即校验并补全邻接关系。"""

    id: str
    name: str = ""
    cells: dict[str, Cell] = field(default_factory=dict)
    # 纯展示用：地形底图的图片路径与铺放范围，引擎不参与任何判定
    terrain: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self._validate_and_link()

    # ---------- 构造与校验 ----------

    def _validate_and_link(self) -> None:
        # 1. 悬空邻居
        dangling: dict[str, list[str]] = {}
        for cell in self.cells.values():
            for nid in cell.neighbors:
                if nid not in self.cells:
                    dangling.setdefault(cell.id, []).append(nid)
        if dangling:
            detail = "; ".join(f"{k} -> {v}" for k, v in dangling.items())
            raise BoardError(f"棋盘 {self.id!r} 存在指向不存在的格的邻居: {detail}")

        # 2. 自环与重复
        for cell in self.cells.values():
            seen: list[str] = []
            for nid in cell.neighbors:
                if nid == cell.id:
                    raise BoardError(f"棋盘 {self.id!r} 中格 {cell.id!r} 不能与自己相邻")
                if nid not in seen:
                    seen.append(nid)
            cell.neighbors = seen

        # 3. 双向补全
        for cell in self.cells.values():
            for nid in list(cell.neighbors):
                back = self.cells[nid].neighbors
                if cell.id not in back:
                    back.append(cell.id)

        # 4. 多边形点数
        for cell in self.cells.values():
            if cell.polygon and len(cell.polygon) < 3:
                raise BoardError(
                    f"棋盘 {self.id!r} 中格 {cell.id!r} 的多边形只有 {len(cell.polygon)} 个点，至少需要 3 个"
                )

    # ---------- 基础访问 ----------

    def bounds(self) -> tuple[float, float, float, float]:
        """棋盘包围盒（像素）：`(min_x, min_y, max_x, max_y)`。

        给"被迫移动"用——把单位推到场外没有意义，夹到盒子里就好。
        """
        xs: list[float] = []
        ys: list[float] = []
        for cell in self.cells.values():
            for x, y in cell.polygon:
                xs.append(float(x))
                ys.append(float(y))
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))

    def __len__(self) -> int:
        return len(self.cells)

    def __contains__(self, cell_id: object) -> bool:
        return cell_id in self.cells

    def __iter__(self) -> Iterator[Cell]:
        return iter(self.cells.values())

    def cell(self, cell_id: str) -> Cell:
        try:
            return self.cells[cell_id]
        except KeyError:
            raise KeyError(f"棋盘 {self.id!r} 中没有格 {cell_id!r}") from None

    def neighbor_ids(self, cell_id: str) -> list[str]:
        return list(self.cell(cell_id).neighbors)

    def is_adjacent(self, a: str, b: str) -> bool:
        return b in self.cell(a).neighbors

    # ---------- 距离 ----------

    def distances_from(self, start: str) -> dict[str, int]:
        """BFS：从 start 到所有可达格的步数（含 start 自身为 0）。"""
        self.cell(start)  # 不存在则抛错
        dist = {start: 0}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for nid in self.cells[cur].neighbors:
                if nid not in dist:
                    dist[nid] = dist[cur] + 1
                    queue.append(nid)
        return dist

    def distance(self, a: str, b: str) -> int | None:
        """最短路步数；不可达返回 None。

        注意：**两端都必须存在**。"不存在"和"不可达"是两回事——
        前者是调用方传错了 id（抛 KeyError），后者是图上真的走不通（返回 None）。
        少了 b 的校验，写错的 id 会被静默当成"不可达"，排查起来非常难受。
        """
        self.cell(a)
        self.cell(b)
        if a == b:
            return 0
        return self.distances_from(a).get(b)

    def cells_within(self, start: str, max_steps: int) -> dict[str, int]:
        """射程查询：返回步数 <= max_steps 的格及其步数。

        技能射程校验和前端高亮都会用到。max_steps < 0 时返回空字典。
        """
        if max_steps < 0:
            return {}
        return {k: v for k, v in self.distances_from(start).items() if v <= max_steps}

    # ---------- 序列化 ----------

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "cells": [c.to_dict() for c in self.cells.values()],
            "terrain": self.terrain,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Board:
        if "id" not in data:
            raise BoardError("地图数据缺少 id")
        cells: dict[str, Cell] = {}
        for raw in data.get("cells", []):
            cid = raw.get("id")
            if not cid:
                raise BoardError("地图中存在没有 id 的格")
            if cid in cells:
                raise BoardError(f"地图中存在重复的格 id {cid!r}")
            polygon: list[Point] = [(float(p[0]), float(p[1])) for p in raw.get("polygon", [])]
            cell = Cell(
                id=cid,
                label=raw.get("label", ""),
                polygon=polygon,
                neighbors=list(raw.get("neighbors", [])),
                tags=list(raw.get("tags", [])),
                tiles=list(raw.get("tiles", [])),
                terrain_type=raw.get("terrain_type", ""),
            )
            if raw.get("center"):
                cell.center = (float(raw["center"][0]), float(raw["center"][1]))
            else:
                cell.center = cell.centroid()
            cells[cid] = cell
        return cls(
            id=data["id"],
            name=data.get("name", ""),
            cells=cells,
            terrain=data.get("terrain"),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> Board:
        p = Path(path)
        if not p.is_file():
            raise BoardError(f"地图文件不存在: {p}")
        with p.open("r", encoding="utf-8-sig") as f:
            return cls.from_dict(json.load(f))


def load_board(path: str | Path) -> Board:
    """便捷入口，等价于 Board.from_json(path)。"""
    return Board.from_json(path)
