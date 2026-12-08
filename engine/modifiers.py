"""技能参数修正：让目标身上的标签改变技能效果。

场景
----
"亡灵怕火"——火焰技能打到亡灵身上时，伤害数值要被改。这类规则不该写进技能，
也不该写进执行器，而应该挂在**被命中的那一方**身上。

结构
----
技能执行前先经过一个"修正阶段"：
1. 收集目标身上所有带 `on_incoming_skill` 的标签（按 priority、再按标签 id 排序）；
2. 对效果链里的每个 effect，依次把修正指令作用在它的**参数字典**上；
3. 改完的参数再交给真正的 op 处理器。

所以处理器永远看到"已经算过修正"的数值，它自己不需要知道有标签这回事。

三个刻意的边界
--------------
1. 参数类修正只做 `param_add` / `param_mul` / `param_set`，**作用在某个字段上**。
2. `when` 条件只允许**单个键**（skill_tag / caster_has / target_has），
   不允许 and/or/not。要组合逻辑，注册一个 Python 函数，JSON 里用 `{"run": "名字"}`。
   这不是偷懒——一旦允许组合就得发明表达式语言，维护成本会超过收益。
3. 修正**必须写日志**（DEC-12）。不然"15 点的技能只打了 7"看起来就像 bug。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from .journal import KIND_EFFECT
from .tags import TagBook, TagDef
from .unit import TagRef, Unit

if TYPE_CHECKING:  # 只为类型标注，避免和 effects.py 循环导入
    from .effects import EffectContext

__all__ = [
    "HookEntry",
    "PARAM_OPS",
    "PARAM_RUNNERS",
    "register_param_runner",
    "collect_modifiers",
    "apply_modifiers",
    "condition_matches",
]

# 参数类修正 op
PARAM_OPS = ("param_add", "param_mul", "param_set")

# 复杂修正：{名字: (ctx, params, instr) -> None}
PARAM_RUNNERS: dict[str, Callable[..., bool]] = {}


class ModifierError(RuntimeError):
    """修正数据非法。"""


def register_param_runner(name: str):
    def deco(fn: Callable[..., bool]):
        if name in PARAM_RUNNERS:
            raise ModifierError(f"修正函数 {name!r} 重复注册")
        PARAM_RUNNERS[name] = fn
        return fn

    return deco


@dataclass(frozen=True, slots=True)
class HookEntry:
    """某个标签在这次命中上提供的一组修正指令。"""

    tag_id: str
    label: str
    priority: int
    instructions: list[dict[str, Any]] = field(default_factory=list)


def _num(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def condition_matches(ctx: "EffectContext", when: Any, effect: dict[str, Any]) -> bool:
    """判断 `when` 条件是否命中当前这一段效果。

    抽成公开函数，是因为地块"反应"也要用同一套条件语义——
    两处各写一份判断，迟早出现"修正认火焰、反应不认"的分裂。

    两种写法：

    - **单个字典**（老写法）：`{"damage_type": "fire"}`，字典里只能有一个键。
    - **列表**（v0.6）：`[{"damage_type": "fire"}, {"cell_has": "oil"}]`，**列表 = 全部满足（AND）**。

    刻意不支持 OR / NOT / 嵌套：那就要发明表达式语言了。列表里的每一项仍是单键字典，
    所以"条件"最多是"若干条独立判断同时成立"，一眼能读。
    """
    if not when:
        return True
    if isinstance(when, (list, tuple)):
        return all(condition_matches(ctx, item, effect) for item in when)
    if not isinstance(when, dict):
        raise ModifierError(f"when 必须是字典或字典列表: {when!r}")
    if len(when) != 1:
        raise ModifierError(
            f"单个 when 字典只能有一个条件键；要多个条件同时成立，请写成列表: {when!r}"
        )
    key, expected = next(iter(when.items()))
    if key == "skill_tag":
        return ctx.skill is not None and expected in ctx.skill.tag_ids
    if key == "damage_type":
        # 伤害级判断：只看这一段效果实际打的是什么类型。
        # 同一个技能里"火焰 + 物理"两段，只有火焰那段会被改。
        return effect.get("type") == expected
    if key == "caster_has":
        return ctx.caster is not None and ctx.caster.has_tag(expected)
    if key == "target_has":
        return ctx.target_unit is not None and ctx.target_unit.has_tag(expected)
    if key == "cell_has":
        # 2026-12-08：地块标签（state.cell_tags）整套删除。写这个条件的数据
        # 要改成"该格有没有带某个标签的地块单位"——这里先显式报错，别静默失效。
        raise ModifierError(
            "cell_has 条件已废弃（地块标签删除）；请改用地块单位 + on_death 表达"
        )
    raise ModifierError(
        f"未知的 when 条件 {key!r}"
        "（支持 skill_tag / damage_type / caster_has / target_has）"
    )


def _when_ok(ctx: "EffectContext", instr: dict[str, Any], effect: dict[str, Any]) -> bool:
    return condition_matches(ctx, instr.get("when"), effect)


def _collect_from(
    unit: Unit,
    book: TagBook,
    refs: list[TagRef],
    timing: str = "on_incoming_skill",
) -> list[HookEntry]:
    out: list[HookEntry] = []
    for ref in refs:
        tag_def = book.get(ref.id)
        if tag_def is None:
            continue  # 定义缺失由 hooks 层报，这里不重复吵
        instructions = tag_def.effects_at(timing)
        if not instructions:
            continue
        out.append(
            HookEntry(
                tag_id=tag_def.id,
                label=tag_def.label or tag_def.id,
                priority=tag_def.priority,
                instructions=list(instructions),
            )
        )
    return out


def collect_modifiers(
    ctx: "EffectContext", timing: str = "on_incoming_skill"
) -> list[HookEntry]:
    """收集会修正本次技能的标签，按 (priority, 标签 id) 排序。

    两个方向：
    - `on_incoming_skill`：**挨打方**身上的标签（亡灵怕火、潮湿导电）
    - `on_outgoing_skill`：**出手方**身上的标签（虚弱、攀爬时挥不动武器）

    排序是定死的：priority 小的先算，同 priority 按 id 字典序。
    否则"减半"和"加 10"谁先谁后会改变结果，同一个存档能跑出两种数值。
    """
    book = getattr(ctx, "book", None)
    if book is None:
        return []
    source = ctx.caster if timing == "on_outgoing_skill" else ctx.target_unit
    if source is None:
        return []
    refs = [source.tags[k] for k in sorted(source.tags)]
    hooks = _collect_from(source, book, refs, timing)
    hooks.sort(key=lambda h: (h.priority, h.tag_id))
    return hooks


def _apply_instruction(
    ctx: "EffectContext",
    params: dict[str, Any],
    instr: dict[str, Any],
    hook: HookEntry,
) -> None:
    """把一条修正指令作用到 params 上（原地改）。"""
    op = instr.get("op")

    if op == "run":
        name = instr.get("run")
        runner = PARAM_RUNNERS.get(name)  # type: ignore[arg-type]
        if runner is None:
            raise ModifierError(
                f"标签 {hook.tag_id!r} 引用了未注册的修正函数 {name!r}"
                f"（已注册: {sorted(PARAM_RUNNERS)}）"
            )
        runner(ctx, params, instr)
        return

    if op not in PARAM_OPS:
        raise ModifierError(
            f"标签 {hook.tag_id!r} 的修正指令 {op!r} 非法，只支持 {PARAM_OPS} 或 'run'"
        )

    field_name = instr.get("field")
    if not field_name:
        raise ModifierError(f"标签 {hook.tag_id!r} 的 {op} 缺少 field")
    if field_name not in params:
        return  # 这个效果没有该字段，与它无关，静默跳过
    value = instr.get("value", 0)

    old = params[field_name]
    if not isinstance(old, (int, float)):
        raise ModifierError(
            f"标签 {hook.tag_id!r} 试图用 {op} 修改非数值字段 {field_name!r}={old!r}"
        )
    if op == "param_add":
        new = old + value
    elif op == "param_mul":
        new = old * value
    else:
        new = value
    params[field_name] = new

    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=ctx.target_unit.id if ctx.target_unit else "",
        op="modifier",
        before=_num(old),
        after=_num(new),
        note=f"标签「{hook.label}」使 {field_name} {_num(old)} → {_num(new)}",
        tag=hook.tag_id,
        field=field_name,
        modifier=op,
        value=_num(value),
    )


def apply_modifiers(
    ctx: "EffectContext",
    effect: dict[str, Any],
    hooks: list[HookEntry],
) -> dict[str, Any]:
    """返回修正后的 effect **副本**。

    必须复制：`effect` 来自技能数据（`Skill.effects`），是全局共享的。
    原地改它等于永久改写技能定义——第一次打完亡灵，这个技能以后对谁都减半。
    这个 bug 一旦发生很难发现，所以这里一律 `copy.deepcopy`。
    """
    if not hooks:
        return effect

    modified = copy.deepcopy(effect)
    for hook in hooks:
        for instr in hook.instructions:
            if _when_ok(ctx, instr, modified):
                _apply_instruction(ctx, modified, instr, hook)
    return modified
