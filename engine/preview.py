"""技能预判：这一次施放会造成什么。

为什么单独一个模块
------------------
玩家鼠标悬停要看"距离→伤害→斩杀率"，AI 选目标时要用同一套数。
如果各写一份，迟早出现"玩家看到 19.4、AI 算出 21"——两套规则。
所以这里是**唯一**的预判实现，界面和 AI 都只能调它。
"""

from __future__ import annotations

from dataclasses import dataclass

from .checks import death_probability
from .skill import Skill, check_target, distance_m

__all__ = ["SkillPreview", "skill_preview", "base_damage"]


@dataclass(frozen=True, slots=True)
class SkillPreview:
    """一次施放的预估。`ok` 为假时 `reason` 可以直接显示给玩家。"""

    ok: bool
    reason: str = ""
    distance_m: float = 0.0
    power: float = 1.0
    base_damage: float = 0.0
    damage: float = 0.0
    chance: float | None = None


def base_damage(skill: Skill) -> float:
    """技能里"造成伤害"的原始总量（不含距离衰减、不含标签修正）。"""
    total = 0.0
    for eff in skill.effects:
        if eff.get("op") == "damage_add":
            amount = float(eff.get("amount", 0))
            if amount > 0:
                total += amount
    return total


def skill_preview(state, caster_id: str, skill: Skill, cell_id: str) -> SkillPreview:
    check = check_target(state, caster_id, skill, cell_id)
    if not check:
        return SkillPreview(False, check.reason)

    caster = state.unit(caster_id)
    gap = distance_m(state, caster, cell_id)
    power = skill.power_scale(gap)
    base = base_damage(skill)
    damage = base * power

    target = state.unit_at(cell_id)
    chance = None
    if target is not None:
        chance = death_probability(
            target.total_damage(None) + damage, target.resist.value
        )

    return SkillPreview(
        ok=True,
        distance_m=gap,
        power=power,
        base_damage=base,
        damage=damage,
        chance=chance,
    )