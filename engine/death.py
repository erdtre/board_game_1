"""死亡：统一出口。

为什么统一
----------
战斗员的"失去战斗能力"和地块的"毁坏"其实是同一件事：**先跑一遍 `on_death`，
再处理遗体**。各写各的，早晚出现"地块死了但不触发 on_death"这种不对称。

遗体怎么处理（两种单位的区别只在这里）
------------------------------------
- 地块（`kind="zone"`）→ `summon.despawn()`：地形没有"尸体"，直接删，顺手清行动顺序
- 战斗员 → `state.incapacitate()`：留一条"失去战斗能力"的记录（OQ-09：立即移出棋盘）

`on_death` 跑在"处理遗体"**之前**，因为效果里常要引用"我死在哪"
（例：熔岩被打坏 → 原地 summon 一块瓦砾）。
"""

from __future__ import annotations

import random

from .effects import EffectContext, execute_effects
from .modifiers import condition_matches
from .journal import KIND_SYSTEM
from .unit import Unit

__all__ = ["kill"]


def kill(
    state,
    unit: Unit,
    book=None,
    *,
    rng: random.Random | None = None,
    templates=None,
) -> list[str]:
    """让一个单位死亡/毁坏。返回日志行（给界面打印用）。

    幂等：已经不在场上的单位再调用不会重复触发 `on_death`。
    `templates` 是单位模板表，死亡效果里要 `summon` 时必须给。
    """
    if not unit.standing or unit.id not in state.units:
        return []

    lines: list[str] = []
    raw_effects = list(getattr(unit, "on_death", []) or [])
    effects: list[dict] = []
    if raw_effects:
        # `when` 按"最后一次实际掉血的伤害类型"判断（2026-12-08）：
        # 积雪被火烧化 → 泥；被砍碎 → 什么都不留。
        cause = {"type": getattr(unit, "last_damage_type", "")}
        probe = EffectContext(
            state=state,
            target_cell=unit.cell,
            caster=unit,
            target_unit=unit,
            book=book,
            templates=templates,
        )
        for eff in raw_effects:
            if eff.get("when") and not condition_matches(probe, eff["when"], cause):
                continue
            effects.append(eff)
    if effects:
        ctx = EffectContext(
            state=state,
            target_cell=unit.cell,
            caster=unit,
            target_unit=unit,
            skill=None,
            book=book,
            templates=templates,
            rng=rng if rng is not None else random.Random(),
        )
        execute_effects(ctx, effects)
        lines.append(f"{unit.name or unit.id} 的死亡效果结算")
        if unit.id not in state.units:
            return lines      # on_death 里已经把自己移走了

    if getattr(unit, "kind", "combatant") == "zone":
        from .summon import despawn   # 局部导入：despawn 负责写日志和状态校验

        despawn(state, unit.id)
        lines.append(f"{unit.name or unit.id} 毁坏")
        return lines

    cell = unit.cell
    state.incapacitate(unit.id)
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_SYSTEM,
        actor=unit.id,
        action="incapacitate",
        target=unit.id,
        op="incapacitate",
        before=cell,
        after=None,
        note=f"{unit.name or unit.id} 失去战斗能力，移出棋盘",
    )
    lines.append(f"{unit.name or unit.id} 失去战斗能力")
    return lines
