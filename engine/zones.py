"""光环：拥有者回合开始时，对半径内的人生效。

为什么不再叫"区域"
-----------------
地块效果和角色的"光环技能"是同一件事：某个单位在影响它周围。
所以这里只有一个机制——**光环**（`unit.auras`），所有单位都能有。
`kind="zone"` 只表示物理语义（不占位、不能被当目标、不挡路），
不表示"另一套执行方式"。

约定
----
- 光环在**拥有者自己的回合开始**时脉冲一次（`turn.begin_turn` 调 `pulse_auras`）。
- 同 `patch` 的一片地共用一个行动槽：轮到其中任何一个，整片的光环一起脉冲。
- 光环**不作用于拥有者自己**（自己的火环不该烧自己）。要"只打敌人/只加友军"
  需要目标过滤，现在没有，见 HANDOFF §7.8。
"""

from __future__ import annotations

import math
import random
from typing import Iterable

from .effects import EffectContext, execute_effects
from .geometry import unit_xy
from .tags import TagBook
from .unit import Unit

__all__ = ["is_zone", "units_within", "zones", "patch_members", "pulse_auras"]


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

    这是**唯一**的空间查询出口：光环找"谁在我里面"、AI 找"周围有谁"、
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

    `patch` 为空 = 独立单位，只返回它自己。
    """
    patch = getattr(unit, "patch", "")
    if not patch:
        return [unit]
    return sorted(
        (
            u for u in state.units.values()
            if u.standing and getattr(u, "patch", "") == patch
        ),
        key=lambda u: u.id,
    )


def pulse_auras(
    state,
    unit: Unit,
    book: TagBook | None = None,
    *,
    rng: random.Random | None = None,
) -> list[str]:
    """让 `unit`（以及同片地的成员）的光环脉冲一次，返回给人看的日志行。

    调用方是 `turn.begin_turn`——"轮到我，就先让我周围感受一下我"。
    不推回合指针：谁动状态、谁动回合要分开写，撤销和日志才对得上。
    """
    lines: list[str] = []
    for owner in patch_members(state, unit):
        center = unit_xy(state.board, owner)
        if center is None:
            continue
        for aura in getattr(owner, "auras", []):
            if not aura.effects:
                continue
            for target in units_within(state, center, aura.radius):
                if not target.standing or target.id == owner.id:
                    continue
                ctx = EffectContext(
                    state=state,
                    target_cell=target.cell,
                    caster=owner,
                    target_unit=target,
                    skill=None,
                    book=book,
                    rng=rng if rng is not None else random.Random(),
                )
                execute_effects(ctx, aura.effects)
                label = aura.label or (owner.name or owner.id)
                lines.append(f"{label} → {target.name or target.id}")
    return lines
