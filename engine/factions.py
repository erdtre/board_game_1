"""派系与胜负。

规则（本轮定）
--------------
1. **不区分敌我**。技能只有"自身 / 他人 / 空地"三种目标，没有 enemy/ally 过滤。
   所以理论上可以给敌人治疗、也可以砍自己人——要不要这么做由标签和数据决定，
   引擎不拦。
2. **派系关系是固定的**，不随游戏变化。因此这里没有敌对矩阵：
   既然没有任何判定会用到它，留着就是死数据。
3. **胜负 = 最后一个还有活人的参战派系**。不是"敌人死光就赢"——
   两方互为敌人时结果一样，但三方以上时差别很大：
   红死光之后，绿对蓝如果已经无敌可打，也不结束，继续打到只剩一家。

由此推出一个必须接受的后果：**棋盘上每一方都要被清掉才算结束**。
如果你在一个场景里放了"村民"，那村民也算一方，不清场就分不出胜负。
真要排除某方，给它加一个 `participates=False` 字段即可——现在没加，因为你说
"都可以算胜负方"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只为类型标注：state.py 需要导入 Faction，这里不能反过来导入它
    from .state import GameState

__all__ = ["Faction", "FactionError", "load_factions", "standing_sides", "outcome"]


class FactionError(ValueError):
    """派系数据非法。"""


@dataclass(frozen=True, slots=True)
class Faction:
    id: str
    name: str = ""
    color: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise FactionError("派系缺少 id")

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "color": self.color}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Faction:
        return cls(
            id=data["id"],
            name=data.get("name", ""),
            color=data.get("color", ""),
        )


def load_factions(path: str | Path) -> dict[str, Faction]:
    """读一个场景的派系表。

    文件形状：`{"factions": [{"id": "red", "name": "赤军", "color": "#c0392b"}, ...]}`
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"派系文件不存在: {p}")
    with p.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)

    raw = data.get("factions", data if isinstance(data, list) else [])
    out: dict[str, Faction] = {}
    for item in raw:
        faction = Faction.from_dict(item)
        if faction.id in out:
            raise FactionError(f"派系 id 重复: {faction.id!r}（文件 {p.name}）")
        out[faction.id] = faction
    if not out:
        raise FactionError(f"派系文件 {p.name} 里没有任何派系")
    return out


def standing_sides(state: "GameState") -> dict[str, int]:
    """各派系的存活人数。"""
    counts: dict[str, int] = {}
    for unit in state.units.values():
        if unit.standing and getattr(unit, "kind", "combatant") == "combatant":
            counts[unit.side] = counts.get(unit.side, 0) + 1
    return counts


def participants(state: "GameState") -> set[str]:
    """参战派系的集合。

    场景定义过派系就用定义（哪怕某个派系一个兵都没上，也算它"已被清空"）；
    没定义就退化成"上过场的所有 side"。

    注意退化情形取的是**全部单位**的 side，不是**还站着的**——
    如果只从存活者里取，一方被清空后它就消失出池子，于是"参战方只剩一个"，
    胜负反而永远算不出来。这个坑一开始写错过一次。
    """
    if state.factions:
        return set(state.factions)
    return {
        unit.side for unit in state.units.values()
        if getattr(unit, "kind", "combatant") == "combatant"
    }


def outcome(state: "GameState") -> str | None:
    """胜负：只剩一个参战派系还有活人时返回它，否则 None。

    少于两个参战派系时永远返回 None——单方场景不该一开局就"获胜"。
    """
    pool = participants(state)
    if len(pool) < 2:
        return None
    survivors = pool & set(standing_sides(state))
    if len(survivors) == 1:
        return next(iter(survivors))
    return None
