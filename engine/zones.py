"""区域：把"地块效果"当成一个会干涉别人的单位。

为什么这么做
------------
地块上的持续效果（泥沼让人下陷、熔岩让人灼烧）本质是"某个东西在持续对别人做动作"。
把它建模成一个 `kind="zone"` 的单位，就能白嫖已有的东西：
回合钩子、标签、效果链、条件判断、时限、叠层——一条都不用新写。

约定
----
- 区域**只施加标签**，伤害/减速由标签自己的 `turn_start` 结算。
  这样"施加"和"持续"各归各，不会重复扣血。
- 区域不进行动顺序、不占位、不能被攻击、不挡路（这些在引擎各处过滤）。
- 区域每轮开场按先攻依次结算，对 `zone_radius` 内的战斗员执行 `zone_effects`。
"""

from __future__ import annotations

import math
from typing import Iterable

from .effects import EffectContext, execute_effects
from .geometry import unit_xy
from .unit import Unit

__all__ = ["is_zone", "units_within", "zones", "run_zones"]


def is_zone(unit: Unit) -> bool:
    return getattr(unit, "kind", "combatant") == "zone"


def units_within(
    state,
    center: tuple[float, float],
    radius: float,
    *,
    kind: str | None = "combatant",
) -> list[Unit]:
    """以 `center` 为圆心、`radius` 为半径（米）内的单位。

    这是**唯一**的空间查询出口：区域找"谁在我里面"、AI 找"周围有谁"、
    未来的地形代价查询都调它，别各写一份。
    """
    out: list[Unit] = []
    for unit in state.units.values():
        if not unit.standing:
            continue
        if kind is not None and getattr(unit, "kind", "combatant") != kind:
            continue
        xy = unit_xy(state.board, unit)
        if xy is None:
            continue
        if math.dist(xy, center) <= radius + 1e-9:
            out.append(unit)
    return out


def zones(state) -> list[Unit]:
    return [u for u in state.units.values() if u.standing and is_zone(u)]


def run_zones(state, book=None) -> list[tuple[str, str]]:
    """每轮开场：区域按先攻依次结算，对范围内每个战斗员执行自己的效果链。

    返回 [(区域 id, 被打到的单位 id), ...]，方便调用方打印。
    """
    acted: list[tuple[str, str]] = []
    for zone in sorted(zones(state), key=lambda z: -z.initiative.value):
        center = unit_xy(state.board, zone)
        if center is None:
            continue
        radius = float(getattr(zone, "zone_radius", 0.0) or 0.0)
        effects = list(getattr(zone, "zone_effects", []) or [])
        if not effects:
            continue
        for target in units_within(state, center, radius):
            if not target.standing:
                continue
            ctx = EffectContext(
                state=state,
                target_cell=target.cell,
                caster=zone,
                target_unit=target,
                skill=None,
                book=book,
            )
            execute_effects(ctx, effects)
            acted.append((zone.id, target.id))
    return acted