"""失能判定：失能概率、掷骰、离场。

规则从哪来
----------
技能里写 `{"op": "death_check", "rule": "execution"}`，具体用哪种口径由**规则表**决定：

- `execution`：看**全部类型**的伤害积累之和
- `mind_shatter`：只看**心灵**伤害

所以"处决"和"心灵破碎"的差异不在代码里，在数据里（DEC-04）。

公式
----
    p = clamp(D / 100 × 2^(−R / 50), 0, 1)

D 是该规则口径下的伤害积累，R 是死亡抗性。**每 50 点抗性把失能概率减半**：

- R=0 → ×1（就是 D/100，和旧公式在这一点完全相同）
- R=50 → ×0.5（和旧公式相同）
- R=100 → ×0.25（旧公式是 ×0，也就是"免疫"）
- R 没有上限：护甲 +15 永远等价于 ×0.81，不会因为"抗性到顶"而白扔

为什么换成指数而不是线性 `(1 − R/100)`
----------------------------------------
1. 线性式在 R=100 处等于 0 → 出现**硬免疫**，堆多少伤害都杀不死；
2. 线性式的边际价值随底数变化：R=95 时"护甲 +15"只值 5 点，写入即被截断，而且静默；
3. 指数式永远 >0（除非 D=0），"杀不死"应该由**标签免疫**（如构造体对心灵 ×0）表达，
   而不是由公式的零点表达。

抗性本身仍然**不允许为负**（`Stat(minimum=0)`）：这正是"溃逃 −1000 也会被高抗性挡住"的来源，
是有意保留的——"必定"的效果应当能被打断，见 docs/06-content-plan.md §9。

掷骰
----
掷 1–100 的整数，`掷骰 ≤ p × 100` 即失去战斗能力。

为什么用整数骰而不是 0~1 浮点：日志里"掷出 62 / 100"比"掷出 0.62"直观得多，
玩家一眼能看出差多少。代价是 p 的小数部分被吃掉了——p = 0.804 时实际失能概率是 80%，
误差不到 1%。这是有意的取舍。

副作用
------
判定成功时，这里会**直接把人打下棋盘**（`state.incapacitate`），并写日志。
后续效果由 effects.execute_effects 的"目标已失去战斗能力则跳过"统一处理（GAP-05）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .effects import RULEBOOK, EffectContext
from .journal import KIND_CHECK, KIND_SYSTEM

__all__ = [
    "CheckRule",
    "RULES",
    "add_rule",
    "death_probability",
]


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


@dataclass(frozen=True, slots=True)
class CheckRule:
    """一条判定口径。"""

    id: str
    label: str = ""
    damage_types: tuple[str, ...] | None = None  # None = 全部类型之和
    note: str = ""


RULES: dict[str, CheckRule] = {}


def death_probability(damage: float, resist: float) -> float:
    """失能概率。单独抽出来是为了让测试和界面的"预览概率"能直接调用。

    每 50 点抗性把概率减半（详见模块 docstring）；结果截断在 0–1。
    """
    p = (float(damage) / 100.0) * (2.0 ** (-float(resist) / 50.0))
    return max(0.0, min(1.0, p))


def _make_handler(rule: CheckRule):
    def handler(ctx: EffectContext) -> None:
        unit = ctx.target_unit
        if unit is None or not unit.standing:
            return

        damage = unit.total_damage(rule.damage_types)
        resist = unit.resist.value
        p = death_probability(damage, resist)
        roll = ctx.rng.randint(1, 100)
        incapacitated = roll <= p * 100.0

        ctx.log(
            kind=KIND_CHECK,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="death_check",
            note=(
                f"{rule.label or rule.id}判定：失能概率 {p:.0%}，"
                f"掷出 {roll} / 100 → {'失去战斗能力' if incapacitated else '仍在战斗'}"
            ),
            rule=rule.id,
            damage=_num(damage),
            resist=_num(resist),
            probability=round(p, 4),
            roll=roll,
            incapacitated=incapacitated,
            damage_types=list(rule.damage_types) if rule.damage_types else None,
        )

        if incapacitated:
            cell = unit.cell
            ctx.state.incapacitate(unit.id)
            ctx.log(
                kind=KIND_SYSTEM,
                actor=unit.id,
                action="incapacitate",
                target=unit.id,
                op="incapacitate",
                before=cell,
                after=None,
                note=f"{unit.name or unit.id} 失去战斗能力，移出棋盘",
            )

    return handler


def add_rule(rule: CheckRule, *, overwrite: bool = False) -> None:
    """注册一条判定口径，并同时挂进 effects 的规则表。"""
    if rule.id in RULES and not overwrite:
        raise ValueError(f"判定规则 {rule.id!r} 已存在")
    RULES[rule.id] = rule
    RULEBOOK[rule.id] = _make_handler(rule)


# 默认规则。别处 import engine.checks 时自动生效。
add_rule(CheckRule(id="execution", label="处决", damage_types=None, note="全部类型伤害之和"))
add_rule(
    CheckRule(id="mind_shatter", label="心灵破碎", damage_types=("mind",), note="只看心灵伤害")
)
add_rule(
    CheckRule(id="rout", label="溃逃", damage_types=("rout",), note="只看溃逃伤害，主动离场用")
)
