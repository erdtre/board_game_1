"""整局游戏的状态：棋盘 + 角色 + 地块标签 + 回合计数。

职责边界
--------
这里**只管"谁在哪、身上有什么"**，不管规则：
- 移动是否相邻、扣不扣行动力 → 规则层（P3）
- 技能能不能打这么远 → 规则层（P4）
- 谁会死 → 规则层（P6）

这样切分的好处：状态可以整体存成 JSON，读回来一模一样；将来做撤销，
只需要留一份旧的 `to_dict()`，不需要重放所有动作。

为什么地块标签放在这里而不是 Board
--------------------------------
`Board` 是地图资产，一张图要能开一百局。地块上的火海属于"这一局"，
写进 Board 就会污染地图文件。详见 docs/03-domain-model.md §10。
"""

from __future__ import annotations

from math import dist as _math_dist

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .board import Board
from .geometry import PIXELS_PER_METER
from .factions import Faction
from .journal import Journal
from .unit import TagRef, Unit, merge_tag

__all__ = ["StateError", "GameState", "SAVE_VERSION"]

SAVE_VERSION = 2


class StateError(ValueError):
    """游戏状态非法：站到不存在的格、两个角色同格、地块标签挂在不存在的格上……"""


@dataclass(slots=True)
class GameState:
    board: Board
    units: dict[str, Unit] = field(default_factory=dict)
    cell_tags: dict[str, list[TagRef]] = field(default_factory=dict)
    round_no: int = 0
    active_unit_id: str | None = None
    turn_order: list[str] = field(default_factory=list)
    turn_index: int = 0
    turn_started_for: str | None = None
    round_closed: bool = False
    factions: dict[str, Faction] = field(default_factory=dict)
    journal: Journal = field(default_factory=Journal)

    def __post_init__(self) -> None:
        self.validate()

    # ------------------------------------------------------------------ #
    # 完整性
    # ------------------------------------------------------------------ #

    def validate(self) -> None:
        """检查状态自洽。任何一次改动之后都可以再调一次。"""
        # 注意：**不再要求"一格一人"**。位置是连续坐标，`cell` 只是"算在哪块区域"，
        # 两个单位站在同一格是完全合法的（间距由 move_to 的 MIN_UNIT_GAP 管）。
        for unit in self.units.values():
            if unit.cell is None:
                continue
            if unit.cell not in self.board:
                raise StateError(
                    f"角色 {unit.id!r} 站在不存在的格 {unit.cell!r}"
                )
            if not unit.standing:
                raise StateError(
                    f"角色 {unit.id!r} 已失去战斗能力却仍占据格 {unit.cell!r}（离场应清空 cell）"
                )
            # patch 是"同一片地的地块单位共用一个行动槽"，战斗员不该有
            if getattr(unit, "patch", "") and getattr(unit, "kind", "combatant") != "zone":
                raise StateError(
                    f"角色 {unit.id!r} 带着 patch={unit.patch!r}，但 kind 不是 zone"
                    "（同片共用行动槽只属于地块单位）"
                )

        for cell_id in self.cell_tags:
            if cell_id not in self.board:
                raise StateError(f"地块标签挂在不存在的格 {cell_id!r} 上")

        if self.active_unit_id is not None and self.active_unit_id not in self.units:
            raise StateError(f"当前行动角色 {self.active_unit_id!r} 不存在")

        for uid in self.turn_order:
            if uid not in self.units:
                raise StateError(f"行动顺序里有不存在的角色 {uid!r}")
        if not (0 <= self.turn_index <= len(self.turn_order)):
            raise StateError(
                f"turn_index={self.turn_index} 越界（行动顺序长度 {len(self.turn_order)}）："
                "索引等于长度表示本轮已结束"
            )
        if self.turn_started_for is not None and self.turn_started_for not in self.units:
            raise StateError(f"turn_started_for 指向不存在的角色 {self.turn_started_for!r}")

        if self.factions:
            for unit in self.units.values():
                # 区域不属于任何派系，不参与派系校验
                if getattr(unit, "kind", "combatant") != "combatant":
                    continue
                if unit.side not in self.factions:
                    raise StateError(
                        f"角色 {unit.id!r} 的派系 {unit.side!r} 不在派系表里"
                        f"（已定义: {sorted(self.factions)}）"
                    )

    # ------------------------------------------------------------------ #
    # 角色
    # ------------------------------------------------------------------ #

    def unit(self, unit_id: str) -> Unit:
        try:
            return self.units[unit_id]
        except KeyError:
            raise KeyError(f"状态中没有角色 {unit_id!r}") from None

    def unit_at(self, cell_id: str) -> Unit | None:
        """该格上的存活角色。没有就返回 None（空格是常态）。"""
        cands = [
            u for u in self.units.values()
            if u.standing
            and getattr(u, "kind", "combatant") == "combatant"
            and u.cell == cell_id
        ]
        if not cands:
            return None
        if len(cands) == 1 or self.board is None:
            return cands[0]
        center = self.board.cell(cell_id).center
        cm = (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)
        def _gap(u):
            xy = u.pos if u.pos is not None else cm
            return _math_dist((float(xy[0]), float(xy[1])), cm)

        return min(cands, key=_gap)

    def standing_units(self) -> Iterator[Unit]:
        return (u for u in self.units.values() if u.standing)

    def place(self, unit: Unit, cell_id: str) -> None:
        """把角色放到格上。只做合法性检查，不管行动力。"""
        if unit.id in self.units:
            raise StateError(f"角色 id {unit.id!r} 已在棋盘上，不能重复放置")
        if cell_id not in self.board:
            raise StateError(f"格 {cell_id!r} 不存在")
        other = self.unit_at(cell_id)
        if other is not None:
            raise StateError(f"格 {cell_id!r} 已被 {other.id!r} 占据")
        unit.cell = cell_id
        unit.standing = True
        self.units[unit.id] = unit

    def move_unit(self, unit_id: str, dest_cell: str) -> None:
        """改坐标。**不校验相邻、不扣行动力**，那是规则层的事。"""
        unit = self.unit(unit_id)
        if not unit.standing:
            raise StateError(f"角色 {unit_id!r} 已失去战斗能力，不能移动")
        if dest_cell not in self.board:
            raise StateError(f"目标格 {dest_cell!r} 不存在")
        other = self.unit_at(dest_cell)
        if other is not None:
            raise StateError(f"目标格 {dest_cell!r} 已被 {other.id!r} 占据")
        unit.cell = dest_cell

    def incapacitate(self, unit_id: str) -> Unit:
        """失去战斗能力：standing=False、清空 cell（OQ-09 定为立即移出棋盘）。"""
        unit = self.unit(unit_id)
        unit.incapacitate()
        return unit

    def remove_unit(self, unit_id: str) -> Unit:
        """整个移出状态（不是失去战斗能力，是"没这号人"）。"""
        return self.units.pop(unit_id)

    # ------------------------------------------------------------------ #
    # 地块标签
    # ------------------------------------------------------------------ #

    def add_cell_tag(
        self,
        cell_id: str,
        tag: TagRef,
    ) -> TagRef:
        if cell_id not in self.board:
            raise StateError(f"格 {cell_id!r} 不存在")
        tags = self.cell_tags.setdefault(cell_id, [])
        for existing in tags:
            if existing.id == tag.id:
                return merge_tag(existing, tag)
        tags.append(tag)
        return tag

    def cell_tags_of(self, cell_id: str) -> list[TagRef]:
        return list(self.cell_tags.get(cell_id, []))

    def has_cell_tag(self, cell_id: str, tag_id: str) -> bool:
        return any(t.id == tag_id for t in self.cell_tags.get(cell_id, []))

    def remove_cell_tag(self, cell_id: str, tag_id: str) -> bool:
        tags = self.cell_tags.get(cell_id)
        if not tags:
            return False
        kept = [t for t in tags if t.id != tag_id]
        removed = len(kept) != len(tags)
        if kept:
            self.cell_tags[cell_id] = kept
        else:
            del self.cell_tags[cell_id]
        return removed

    def tick_cell_tags(self) -> dict[str, list[str]]:
        """回合推进：地块标签倒计时，返回 {格id: [到期的标签id]}。"""
        expired: dict[str, list[str]] = {}
        for cell_id in list(self.cell_tags):
            tags = self.cell_tags[cell_id]
            gone = [t.id for t in tags if t.tick()]
            if gone:
                expired[cell_id] = gone
                kept = [t for t in tags if t.id not in gone]
                if kept:
                    self.cell_tags[cell_id] = kept
                else:
                    del self.cell_tags[cell_id]
        return expired

    # ------------------------------------------------------------------ #
    # 序列化
    # ------------------------------------------------------------------ #

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": SAVE_VERSION,
            "board": self.board.to_dict(),
            "units": [u.to_dict() for u in self.units.values()],
            "cell_tags": {cid: [t.to_dict() for t in ts] for cid, ts in self.cell_tags.items()},
            "round_no": self.round_no,
            "active_unit_id": self.active_unit_id,
            "turn_order": list(self.turn_order),
            "turn_index": self.turn_index,
            "turn_started_for": self.turn_started_for,
            "round_closed": self.round_closed,
            "factions": [f.to_dict() for f in self.factions.values()],
            "log": self.journal.to_list(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GameState:
        board = Board.from_dict(data["board"])
        units: dict[str, Unit] = {}
        for raw in data.get("units", []):
            unit = Unit.from_dict(raw)
            if unit.id in units:
                raise StateError(f"存档中存在重复的角色 id {unit.id!r}")
            units[unit.id] = unit
        cell_tags = {
            cid: [TagRef.from_dict(t) for t in tags]
            for cid, tags in data.get("cell_tags", {}).items()
        }
        return cls(
            board=board,
            units=units,
            cell_tags=cell_tags,
            round_no=int(data.get("round_no", 0)),
            active_unit_id=data.get("active_unit_id"),
            turn_order=list(data.get("turn_order", [])),
            turn_index=int(data.get("turn_index", 0)),
            turn_started_for=data.get("turn_started_for"),
            round_closed=bool(data.get("round_closed", False)),
            factions={
                f["id"]: Faction.from_dict(f) for f in data.get("factions", [])
            },
            journal=Journal.from_list(data.get("log")),
        )

    def copy(self) -> GameState:
        """深拷贝。撤销功能会用它留快照。"""
        return GameState.from_dict(self.to_dict())

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return p

    @classmethod
    def load(cls, path: str | Path) -> GameState:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"存档不存在: {p}")
        with p.open("r", encoding="utf-8-sig") as f:
            data = json.load(f)
        version = int(data.get("version", 0))
        if version > SAVE_VERSION:
            # 比引擎新 → 很可能有不认识的字段，宁可拒绝也不要读出一半
            raise StateError(
                f"存档版本 {version} 比当前引擎（{SAVE_VERSION}）新，无法读取"
            )
        # 旧版本（含没有 version 字段的）走 `from_dict` 里的兼容解析
        return cls.from_dict(data)
