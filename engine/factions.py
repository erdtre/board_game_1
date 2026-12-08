"""派系与胜负。

规则（本轮定）
--------------
1. **不区分敌我**。技能只有"自身 / 他人 / 空地"三种目标，没有 enemy/ally 过滤。
   所以理论上可以给敌人治疗、也可以砍自己人——要不要这么做由标签和数据决定，
   引擎不拦。
2. **派系关系是固定的**，不随游戏变化。因此这里没有敌对矩阵：
   既然没有任何判定会用到它，留着就是死数据。
3. **胜负是玩家视角**（2026-12-08 用户改的，取代原来的"最后一家存活"）：
   **红方（`PLAYER_SIDE`）全灭 = 输**；**场上只剩红方（和中立）站着 = 赢**。
   三方图里红方一死就结束，不再看着绿蓝互殴到最后一个死。
   `outcome()` 返回 `"win"` / `"lose"` / `None`（未结束）——判断"还要不要继续"
   只认它，别处不要自己数人头。

参战派系由场景的 `factions` 表决定；没定义就退化成"上过场的所有 side"（见 `participants`）。
中立（`NEUTRAL_SIDE`）不算参战方，也不参与胜负。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只为类型标注：state.py 需要导入 Faction，这里不能反过来导入它
    from .state import GameState

__all__ = [
    "PLAYER_SIDE",
    "NEUTRAL_SIDE",
    "Faction",
    "FactionError",
    "load_factions",
    "standing_sides",
    "outcome",
]

# 玩家操作的阵营。AI 归属（ai.py）和胜负判定共用这一个来源，别在别处再写一遍 "red"。
PLAYER_SIDE = "red"
# 中立：不算参战方，也不参与胜负（区域全是 neutral）。
NEUTRAL_SIDE = "neutral"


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


def outcome(state: "GameState", player_side: str = PLAYER_SIDE) -> str | None:
    """玩家视角的胜负：`"win"` / `"lose"` / `None`（还没结束）。

    规则（用户 2026-12-08 定）：
    - **玩家方全灭 = 输**，哪怕场上还剩好几个派系在打；
    - **只剩玩家方（和中立）站着 = 赢**；
    - 单方场景、或场景里根本没有 `player_side`，返回 None ——
      沙盒/测试图不该一开局就"获胜"或"失败"（和旧规则同一个理由）。
    """
    pool = participants(state) - {NEUTRAL_SIDE}
    if len(pool) < 2 or player_side not in pool:
        return None

    alive = {
        unit.side
        for unit in state.units.values()
        if unit.standing
        and getattr(unit, "kind", "combatant") == "combatant"
        and unit.side != NEUTRAL_SIDE
    }
    if player_side not in alive:
        return "lose"
    if alive - {player_side}:
        return None
    return "win"
