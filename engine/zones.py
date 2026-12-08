"""区域：把"地块效果"当成一个会干涉别人的单位。

为什么这么做
-----------
地块上的持续效果（泥沼让人下陷、熔岩让人灼烧）本质是"某个东西在持续对别人做动作"。
把它建模成一个 `kind="zone"` 的单位，就能白嫖已有的东西：
回合钩子、标签、效果链、条件判断、时限、叠层——一条都不用新写。

约定（2026-12-08 改过）
---------------------
- 区域**只施加标签**，伤害/减速由标签自己的 `turn_start` 结算。
  这样"施加"和"持续"各归各，不会重复扣血。
- **区域进行动顺序**（`turn.order_and_rolls` 里和战斗员一起排），有自己的一回合：
  轮到它时 `take_turn` 把效果结算一遍，然后自动结束——它没有选择可做。
- **一片地（同 `patch`）共用一个行动槽**：多个小地块单位拼成形状自由的大地块，
  轮到其中任何一个，整片一起结算；`turn.end_turn` 会跳过同片剩下的成员。
- 区域不占位、不能被攻击、不挡路（这些在引擎各处按 `kind` 过滤）。
"""

from __future__ import annotations

import math
import random
from typing import Iterable

from .effects import EffectContext, execute_effects
from .geometry import unit_xy
from .tags import TagBook
from .unit import Unit

__all__ = ["is_zone", "units_within", "zones", "patch_members", "take_turn"]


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


def patch_members(state, unit: Unit) -> list[Unit]:
    """和 `unit` 同一片地的所有成员，按 id 排序（结算顺序要稳定）。

    `patch` 为空 = 独立区域，只返回它自己。
    """
    patch = getattr(unit, "patch", "")
    if not patch:
        return [unit]
    return sorted(
        (
            u for u in state.units.values()
            if u.standing and is_zone(u) and getattr(u, "patch", "") == patch
        ),
        key=lambda u: u.id,
    )


def take_turn(
    state,
    unit: Unit,
    book: TagBook | None = None,
    *,
    rng: random.Random | None = None,
) -> list[str]:
    """区域单位的回合：把**整片地**的效果依次结算，返回给人看的日志行。

    调用方负责推进回合（`turn.end_turn`），这里只结算——和 AI 一样，
    "谁动状态、谁动回合指针"要分开，否则撤销和日志都对不上。
    """
    lines: list[str] = []
    for zone in patch_members(state, unit):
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
                rng=rng if rng is not None else random.Random(),
            )
            execute_effects(ctx, effects)
            lines.append(f"{zone.name or zone.id} → {target.name or target.id}")
    return lines
