"""光环：拥有者周围的一片区域，**只负责上标签**。

语义（2026-12-08 用户定）
------------------------
1. **进入即上标签**：任何单位移动进入某个光环范围，立刻被上标签
   （`on_moved`，由 `actions.move_to/move`、`summon.spawn` 调用）。
2. **每回合续期**：光环拥有者自己的回合开始时，对范围内的人把标签**续期**
   （`refresh_auras`，由 `turn.begin_turn` 调用）——站着不动也不会掉。
3. **离开不摘标签**：标签靠自己的时限自然到期（用户选 A）。
4. **同标签不叠层**：光环里的 `tag_add` 一律写 `"refresh": true`，两个泥沼
   不会把减速叠成两层（用户选 A）。
5. **光环不造成伤害**：伤害永远由标签在"**标签持有者本人**的回合"结算
   （`tag.hooks.turn_start`）。光环只负责"把标签放上去"。

地块单位不是特殊机制
------------------
地块就是"一个带光环的单位"：`kind="zone"` 只决定物理语义
（不占位、不能被当目标、不挡路）。它仍然占一个行动槽，因为它的回合要做
"续期"这件事；同 `patch` 的一片地共用一个槽。
"""

from __future__ import annotations

import math
import random
from typing import Iterable

from .effects import EffectContext, execute_effects
from .geometry import unit_xy
from .tags import TagBook
from .unit import Aura, Unit

__all__ = [
    "is_zone",
    "units_within",
    "zones",
    "patch_members",
    "iter_auras",
    "refresh_auras",
    "on_moved",
]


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
    """和 `unit` 同一片地的所有成员，按 id 排序（结算顺序要稳定）。"""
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


def iter_auras(state) -> Iterable[tuple[Unit, Aura]]:
    """棋盘上所有（活着的）单位的所有光环。"""
    for owner in state.units.values():
        if not owner.standing:
            continue
        for aura in getattr(owner, "auras", []):
            yield owner, aura


def _fire(state, owner: Unit, aura: Aura, target: Unit, book: TagBook | None) -> None:
    """让一条光环作用在一个目标身上（就是跑它的效果链）。"""
    ctx = EffectContext(
        state=state,
        target_cell=target.cell,
        caster=owner,
        target_unit=target,
        skill=None,
        book=book,
        rng=random.Random(),
    )
    execute_effects(ctx, aura.effects)


def refresh_auras(
    state,
    unit: Unit,
    book: TagBook | None = None,
) -> list[str]:
    """**拥有者回合开始**：对范围内的人续期标签（同 patch 的成员一起）。

    这是"站着不动也会一直生效"的来源。因为数据里写的是 `refresh: true`，
    续期不会叠层；离开之后靠标签自己的时限到期（`turn.end_turn` 里倒计时）。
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
                _fire(state, owner, aura, target, book)
                lines.append(f"{aura.label or owner.name or owner.id} → {target.name or target.id}")
    return lines


def _inside(point, center: tuple[float, float], radius: float) -> bool:
    return math.dist(point, center) <= radius + 1e-9


def on_moved(
    state,
    unit: Unit,
    *,
    before: tuple[float, float] | None,
    after: tuple[float, float] | None,
    book: TagBook | None = None,
) -> list[str]:
    """单位移动之后结算"**进入**光环"（双向）。

    - `before` / `after` 是移动前后的坐标（米）。`before=None` 表示"凭空出现"
      （召唤），此时把所有当前覆盖到的都算作"进入"。
    - 只处理"之前不在、现在在"的差集：本来就在里面的人不会重复上标签
      （续期由拥有者的回合负责）。
    - `after=None`（离场）不做任何事——离开不摘标签（用户定）。
    """
    lines: list[str] = []
    if after is None:
        return lines

    # ① 我走进了别人的光环
    for owner, aura in iter_auras(state):
        if owner.id == unit.id:
            continue
        owner_xy = unit_xy(state.board, owner)
        if owner_xy is None:
            continue
        if not _inside(after, owner_xy, aura.radius):
            continue
        if before is not None and _inside(before, owner_xy, aura.radius):
            continue  # 本来就在里面
        _fire(state, owner, aura, unit, book)
        lines.append(f"{aura.label or owner.name or owner.id} → {unit.name or unit.id}")

    # ② 我的光环罩住了别人（因为我移动）
    my_xy = unit_xy(state.board, unit)
    if my_xy is None:
        return lines
    for aura in getattr(unit, "auras", []):
        if not aura.effects:
            continue
        for target in units_within(state, my_xy, aura.radius):
            if not target.standing or target.id == unit.id:
                continue
            if before is not None:
                target_xy = unit_xy(state.board, target)
                if target_xy is not None and _inside(target_xy, before, aura.radius):
                    continue  # 之前就在我光环里
            _fire(state, unit, aura, target, book)
            lines.append(f"{aura.label or unit.name or unit.id} → {target.name or target.id}")
    return lines
