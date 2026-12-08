"""效果执行：技能身上那串 op 的落地实现。

一个 op 是数据里的一个字典：`{"op": "damage_add", "type": "physical", "amount": 15}`。
这里给每个 op 名注册一个处理器，执行时按顺序跑。**加新效果 = 注册一个函数**，
不用改执行循环，也不用改技能数据格式。

两条硬规矩
----------
1. **每个 op 都要写日志，带前值 → 后值**（DEC-12）。没有日志的效果视为没实现完。
2. **目标失去战斗能力后，剩余 op 全部跳过**（GAP-05 的默认）。

还没做的
--------
- 目标身上标签对技能参数的修正（`on_incoming_skill`）→ P5。执行循环里标了插入点。
- `death_check` 的具体算法 → P6。现在调用未注册的规则只会写一条"未实现"日志，
  不会静默成功，也不会假装判过。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from .geometry import cell_xy, unit_xy
from .journal import KIND_CHECK, KIND_EFFECT, KIND_SYSTEM
from .modifiers import apply_modifiers, collect_modifiers, condition_matches
from .skill import Skill
from .state import GameState
from .tags import TagBook
from .unit import Modifier, TagRef, Unit, UnitTemplate, apply_passive, clear_passive

__all__ = [
    "EffectError",
    "EffectContext",
    "OP_REGISTRY",
    "RULEBOOK",
    "register_op",
    "register_rule",
    "execute_effects",
    "ops",
]

# 判定规则表：{规则id: 处理函数}。P6 往里注册 execution / mind_shatter。
RULEBOOK: dict[str, Callable[["EffectContext"], None]] = {}

OP_REGISTRY: dict[str, Callable[["EffectContext", dict[str, Any]], None]] = {}


class EffectError(RuntimeError):
    """效果数据非法或执行不下去。属于"程序/数据写错了"，不是游戏规则失败。"""


@dataclass(slots=True)
class EffectContext:
    """一次技能施放的全部上下文。"""

    state: GameState
    target_cell: str
    caster: Unit | None = None
    target_unit: Unit | None = None
    skill: Skill | None = None
    rng: random.Random = field(default_factory=random.Random)
    rulebook: dict[str, Callable[["EffectContext"], None]] = field(
        default_factory=lambda: RULEBOOK
    )
    book: TagBook | None = None
    # 单位模板表（`{模板id: UnitTemplate}`）。只有 `summon` 用得上；
    # 不给的话召唤类技能会显式报错，而不是悄悄什么都不做。
    templates: dict[str, UnitTemplate] | None = None
    # 这次效果的"原点"（米）：范围技能是落点中心，单体技能是施法者位置。
    # 推/拉要沿着"原点 → 目标"的方向，所以必须能传下来。
    origin_xy: tuple[float, float] | None = None
    # 距离衰减后的威力系数（1.0 = 不衰减）。由 actions.use_skill 算好传进来，
    # op 自己不用关心距离，只按这个系数缩放。
    power_scale: float = 1.0

    # ---- 便捷 ----

    @property
    def round_no(self) -> int:
        return self.state.round_no

    @property
    def caster_name(self) -> str:
        return _name(self.caster)

    @property
    def skill_name(self) -> str:
        return "" if self.skill is None else (self.skill.name or self.skill.id)

    def log(self, **kwargs: Any):
        return self.state.journal.add(round_no=self.round_no, **kwargs)


# --------------------------------------------------------------------------- #
# 注册器
# --------------------------------------------------------------------------- #


def register_op(name: str):
    """把一个函数注册成 op 处理器。"""

    def deco(fn: Callable[["EffectContext", dict[str, Any]], None]):
        if name in OP_REGISTRY:
            raise EffectError(f"op {name!r} 重复注册")
        OP_REGISTRY[name] = fn
        return fn

    return deco


def register_rule(name: str):
    """注册一条判定规则（P6 用）。"""

    def deco(fn: Callable[["EffectContext"], None]):
        if name in RULEBOOK:
            raise EffectError(f"判定规则 {name!r} 重复注册")
        RULEBOOK[name] = fn
        return fn

    return deco


def ops() -> list[str]:
    return sorted(OP_REGISTRY)


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _name(unit: Unit | None) -> str:
    if unit is None:
        return ""
    return unit.name or unit.id


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def _require_unit(ctx: EffectContext, op_name: str) -> Unit | None:
    """需要目标角色的 op 用这个。空地上一律落空，但要留日志。"""
    if ctx.target_unit is None:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=ctx.target_cell,
            op=op_name,
            note="目标格上没有角色，效果落空",
        )
        return None
    return ctx.target_unit


def _require_param(params: dict[str, Any], key: str, op_name: str) -> Any:
    value = params.get(key)
    if value is None:
        raise EffectError(f"op {op_name!r} 缺少参数 {key!r}")
    return value


def _cell_tag_stacks(state: GameState, cell_id: str, tag_id: str) -> int:
    for tag in state.cell_tags.get(cell_id, []):
        if tag.id == tag_id:
            return tag.stacks
    return 0


def _resolve_cells(ctx: EffectContext, selector: str) -> list[str]:
    """把选择器翻译成一串格 id。"""
    needs_caster = selector in ("self_cell", "adjacent") or selector.startswith("range:")
    if needs_caster and (ctx.caster is None or ctx.caster.cell is None):
        raise EffectError(f"选择器 {selector!r} 需要施法者站在棋盘上")

    if selector == "target_cell":
        return [ctx.target_cell]
    if selector == "self_cell":
        assert ctx.caster is not None and ctx.caster.cell is not None
        return [ctx.caster.cell]
    if selector == "adjacent":
        assert ctx.caster is not None and ctx.caster.cell is not None
        return ctx.state.board.neighbor_ids(ctx.caster.cell)
    if selector.startswith("range:"):
        raw = selector.split(":", 1)[1]
        try:
            radius = int(raw)
        except ValueError:
            raise EffectError(f"选择器 {selector!r} 的半径不是整数: {raw!r}") from None
        assert ctx.caster is not None and ctx.caster.cell is not None
        return list(ctx.state.board.cells_within(ctx.caster.cell, radius))
    raise EffectError(f"未知的选择器 {selector!r}（支持 target_cell / self_cell / adjacent / range:n）")


def _stat_of(unit: Unit, name: str):
    if name == "resist":
        return unit.resist
    if name == "initiative":
        return unit.initiative
    if name == "ap_max":
        return unit.ap_max
    raise EffectError(
        f"不支持的数值 {name!r}（支持 resist / initiative / ap_max；行动力请用 ap_add）"
    )


@register_op("stat_set")
def _stat_set(ctx: EffectContext, params: dict[str, Any]) -> None:
    """把一个数值直接设成指定值（永久，改基础值）。

    和 `stat_modifier` 的区别：那个挂的是临时修正（可到期），这个改的是**基础值**。
    "溃逃时把死亡抗性设为 0" 这类效果要用这个——它是状态改变，不是 buff。
    """
    unit = _require_unit(ctx, "stat_set")
    if unit is None:
        return
    stat_name = _require_param(params, "stat", "stat_set")
    stat = _stat_of(unit, stat_name)
    value = float(_require_param(params, "value", "stat_set"))
    before = stat.value
    stat.set_base(value)
    after = stat.value
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="stat_set",
        before=_num(before),
        after=_num(after),
        note=f"{stat_name} 设为 {_num(after)}",
        stat=stat_name,
        value=_num(after),
    )


# --------------------------------------------------------------------------- #
# op：数值
# --------------------------------------------------------------------------- #


@register_op("damage_add")
def _damage_add(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "damage_add")
    if unit is None:
        return
    type_id = _require_param(params, "type", "damage_add")
    amount = float(params.get("amount", 0))
    # 只缩放"造成伤害"，不缩放治疗（负值）
    if amount > 0 and ctx.power_scale != 1.0:
        amount *= ctx.power_scale
    before = unit.damage_of(type_id)
    unit.add_damage(type_id, amount)
    after = unit.damage_of(type_id)
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="damage_add",
        before=_num(before),
        after=_num(after),
        note=f"{type_id} 伤害积累",
        type=type_id,
        amount=_num(amount),
    )


@register_op("damage_remove")
def _damage_remove(ctx: EffectContext, params: dict[str, Any]) -> None:
    """减少伤害积累（治疗）。

    和"负的 `damage_add`"的区别：那个必须写 `type`，一次只能治一种伤
    （「包扎」只能减物理）；这里不写 `type` 就是**减总伤**——从积累最多的
    类型开始扣，扣到够为止。被火 + 物理打残的人也能一次治回来。

    写的 `type` 就只减那一类，用来做"只解火伤"这种针对性治疗。
    """
    unit = _require_unit(ctx, "damage_remove")
    if unit is None:
        return
    amount = float(params.get("amount", 0))
    if amount <= 0:
        # 显式失败：写错成 0 或负数时，"治疗没效果"会让人以为是别处的 bug
        raise EffectError(f"damage_remove 的 amount 必须大于 0，收到 {amount}（加伤害请用 damage_add）")

    type_id = params.get("type")
    if type_id:
        pool = {type_id: unit.damage_of(type_id)}
    else:
        pool = {t: unit.damage_of(t) for t in unit.damage}

    before = unit.total_damage(None)
    left = amount
    removed = 0.0
    for t in sorted(pool, key=lambda k: -pool[k]):
        if left <= 0:
            break
        take = min(pool[t], left)
        if take <= 0:
            continue
        unit.add_damage(t, -take)      # Stat 自带下限 0，不会扣成负数
        left -= take
        removed += take
    after = unit.total_damage(None)
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="damage_remove",
        before=_num(before),
        after=_num(after),
        note=f"减少伤害积累 {_num(removed)}（{'总伤' if not type_id else type_id}）",
        amount=_num(removed),
        **({"type": type_id} if type_id else {}),
    )


@register_op("resist_add")
def _resist_add(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "resist_add")
    if unit is None:
        return
    amount = float(params.get("amount", 0))
    before = unit.resist.value
    unit.add_resist(amount)
    after = unit.resist.value
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="resist_add",
        before=_num(before),
        after=_num(after),
        note="死亡抗性",
        amount=_num(amount),
    )


@register_op("ap_add")
def _ap_add(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "ap_add")
    if unit is None:
        return
    amount = float(params.get("amount", 0))
    before = unit.ap
    unit.add_ap(amount)
    after = unit.ap
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="ap_add",
        before=_num(before),
        after=_num(after),
        note="行动力",
        amount=_num(amount),
    )


@register_op("stat_modifier")
def _stat_modifier(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "stat_modifier")
    if unit is None:
        return
    stat_name = _require_param(params, "stat", "stat_modifier")
    stat = _stat_of(unit, stat_name)
    kind = params.get("kind", "add")
    value = float(params.get("value", 0))
    duration = params.get("duration")
    mod_id = params.get("id") or f"{ctx.skill_name or 'effect'}:{stat_name}"
    before = stat.value
    stat.add_modifier(
        Modifier(
            id=mod_id,
            kind=kind,
            value=value,
            source=ctx.skill_name,
            duration=duration,
        )
    )
    after = stat.value
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="stat_modifier",
        before=_num(before),
        after=_num(after),
        note=f"{stat_name} 修正（{kind} {_num(value)}，{duration if duration else '永久'}）",
        stat=stat_name,
        modifier=mod_id,
    )


# --------------------------------------------------------------------------- #
# op：标签
# --------------------------------------------------------------------------- #


def _default_duration(ctx: EffectContext, tag_id: str) -> int | None:
    """这个标签自带的默认时限（`TagDef.duration_default`）。

    op 里没写 `duration` 时用它，这样"中毒 3 回合"这种设定写在标签定义里就够了，
    不用每个技能再抄一遍。写了 `"duration": null` 仍然是**永久**（显式覆盖）。
    """
    book = getattr(ctx, "book", None)
    if book is None:
        return None
    tag_def = book.get(tag_id)
    return None if tag_def is None else tag_def.duration_default


def _duration_of(ctx: EffectContext, params: dict[str, Any], tag_id: str) -> int | None:
    if "duration" in params:
        return params["duration"]
    return _default_duration(ctx, tag_id)


@register_op("tag_add")
def _tag_add(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "tag_add")
    if unit is None:
        return
    tag_id = _require_param(params, "tag", "tag_add")
    before = unit.tags[tag_id].stacks if tag_id in unit.tags else 0
    duration = _duration_of(ctx, params, tag_id)
    ref = TagRef(
        id=tag_id,
        params=dict(params.get("params", {})),
        duration=duration,
        stacks=int(params.get("stacks", 1)),
    )
    if params.get("refresh"):
        # 只是续期（地块每回合补一次），不叠层
        unit.refresh_tag(ref)
    else:
        unit.add_tag(ref)
    tag_def = ctx.book.get(tag_id) if ctx.book is not None else None
    if tag_def is not None and tag_def.passive_add:
        apply_passive(unit, tag_def, unit.tags[tag_id].stacks)
    after = unit.tags[tag_id].stacks
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="tag_add",
        before=before,
        after=after,
        note=f"标签 {tag_id}（层数）",
        tag=tag_id,
        duration=duration,
    )


@register_op("tag_remove")
def _tag_remove(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "tag_remove")
    if unit is None:
        return
    tag_id = _require_param(params, "tag", "tag_remove")
    before = unit.tags[tag_id].stacks if tag_id in unit.tags else 0
    unit.remove_tag(tag_id)
    clear_passive(unit, tag_id)
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="tag_remove",
        before=before,
        after=0,
        note=f"移除标签 {tag_id}",
        tag=tag_id,
    )


@register_op("cell_tag_add")
def _cell_tag_add(ctx: EffectContext, params: dict[str, Any]) -> None:
    tag_id = _require_param(params, "tag", "cell_tag_add")
    selector = params.get("selector", "target_cell")
    cells = _resolve_cells(ctx, selector)
    if not cells:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=ctx.target_cell,
            op="cell_tag_add",
            note=f"选择器 {selector} 没有选中任何格",
        )
        return
    for cell_id in cells:
        before = _cell_tag_stacks(ctx.state, cell_id, tag_id)
        ctx.state.add_cell_tag(
            cell_id,
            TagRef(
                id=tag_id,
                params=dict(params.get("params", {})),
                duration=_duration_of(ctx, params, tag_id),
                stacks=int(params.get("stacks", 1)),
            ),
        )
        after = _cell_tag_stacks(ctx.state, cell_id, tag_id)
        ctx.log(
            kind=KIND_EFFECT,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=cell_id,
            op="cell_tag_add",
            before=before,
            after=after,
            note=f"地块标签 {tag_id}（层数）",
            tag=tag_id,
            selector=selector,
        )


@register_op("cell_tag_remove")
def _cell_tag_remove(ctx: EffectContext, params: dict[str, Any]) -> None:
    """移除地块标签。和 `cell_tag_add` 对称，是"地块反应"的另一半。

    地块的变化规则因此可以写成：**命中条件 → 加/减哪块地上的哪个标签**。
    例：燃烧地表再被火焰打中 → 移除自己、换成火海（data/tags/burning_ground.json）。
    """
    tag_id = _require_param(params, "tag", "cell_tag_remove")
    selector = params.get("selector", "target_cell")
    cells = _resolve_cells(ctx, selector)
    if not cells:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=ctx.target_cell,
            op="cell_tag_remove",
            note=f"选择器 {selector} 没有选中任何格",
        )
        return
    for cell_id in cells:
        before = _cell_tag_stacks(ctx.state, cell_id, tag_id)
        removed = ctx.state.remove_cell_tag(cell_id, tag_id)
        after = _cell_tag_stacks(ctx.state, cell_id, tag_id)
        ctx.log(
            kind=KIND_EFFECT,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=cell_id,
            op="cell_tag_remove",
            before=before,
            after=after,
            note=(f"地块标签 {tag_id} 被移除" if removed else f"地块标签 {tag_id} 本来就不在"),
            tag=tag_id,
            selector=selector,
            removed=removed,
        )


@register_op("grant_skill")
def _grant_skill(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "grant_skill")
    if unit is None:
        return
    skill_id = _require_param(params, "skill_id", "grant_skill")
    before = len(unit.skill_ids)
    if skill_id not in unit.skill_ids:
        unit.skill_ids.append(skill_id)
    ctx.log(
        kind=KIND_EFFECT,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=unit.id,
        op="grant_skill",
        before=before,
        after=len(unit.skill_ids),
        note=f"授予技能 {skill_id}",
        skill_id=skill_id,
    )


# --------------------------------------------------------------------------- #
# op：判定与杂项
# --------------------------------------------------------------------------- #


@register_op("summon")
def _summon(ctx: EffectContext, params: dict[str, Any]) -> None:
    """在落点上生成一个新单位。

    参数：`template`（必填，`data/units/` 里的模板 id）、`side`（`"caster"` 或具体
    阵营，默认 `caster`）、`at`（`target_cell` / `caster_cell`）、`offset`（米，可选）。

    失败一律 `EffectError`：模板表没传、模板不存在、落点被人占着。界面要接住它并
    显示给玩家——"花了 3AP 什么都没发生"是最难查的那种问题。
    """
    from . import summon as summon_mod  # 局部导入，避免 effects ↔ summon 顶层成环

    template_id = _require_param(params, "template", "summon")
    if ctx.templates is None:
        raise EffectError(
            "summon 需要模板表，调用方要传 templates=load_templates(data/units)"
        )
    template = ctx.templates.get(template_id)
    if template is None:
        raise EffectError(f"模板 {template_id!r} 不存在（检查 data/units/）")

    side = str(params.get("side", "caster"))
    if side == "caster":
        if ctx.caster is None:
            raise EffectError("summon 写的是 side='caster'，但没有施法者")
        side = ctx.caster.side

    at = str(params.get("at", "target_cell"))
    if at == "caster_cell":
        if ctx.caster is None or ctx.caster.cell is None:
            raise EffectError("summon 写的是 at='caster_cell'，但施法者不在棋盘上")
        cell_id = ctx.caster.cell
    else:
        cell_id = ctx.target_cell

    offset = params.get("offset") or (0.0, 0.0)
    base = cell_xy(ctx.state.board, cell_id)
    pos = (base[0] + float(offset[0]), base[1] + float(offset[1]))
    ignore = (ctx.caster,) if ctx.caster is not None else ()
    summon_mod.spawn(
        ctx.state, template, cell_id, side=side, pos=pos, ignore=ignore,
        book=ctx.book, after=ctx.caster,
    )


@register_op("despawn")
def _despawn(ctx: EffectContext, params: dict[str, Any]) -> None:
    """把单位从棋盘上彻底删掉（不是"失去战斗能力"）。

    `target`：`"target"`（默认，技能目标）或 `"caster"`（也用来写"召唤物到点自毁"）。

    ⚠️ 删掉之后这个单位就不在 `state.units` 里了，后面**不要再引用它**——
    所以约定：`despawn` 写在一个效果链的**最后**。
    """
    from . import summon as summon_mod

    who = str(params.get("target", "target"))
    unit = ctx.caster if who == "caster" else ctx.target_unit
    if unit is None:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=ctx.target_cell,
            op="despawn",
            note="没有可离场的单位（目标为空）",
        )
        return
    summon_mod.despawn(ctx.state, unit.id)


@register_op("area")
def _area(ctx: EffectContext, params: dict[str, Any]) -> None:
    """范围效果：对**落点半径内所有单位**各跑一遍嵌套的 `effects`。

    这是"范围伤害"的唯一实现——里层写 `damage_add` / `death_check` 什么都行，
    所以同一次范围结算既能打伤害、也能上标签、也能触发斩杀。

    约定（2026-12-08 用户定）：
    - 落点 = 技能的目标格中心；半径按**米**
    - **全打**：范围内所有单位，包括施法者自己和友军（`kind=None` → 地块也会被打到）
    - 距离衰减沿用"施法者到落点"那一次，圈内每个人一样
    - 结算顺序按单位 id 排序，保证日志和结果稳定
    """
    from .auras import units_within   # 局部导入：auras 依赖 effects，不能反过来顶层引用

    radius = float(_require_param(params, "radius", "area"))
    if radius <= 0:
        raise EffectError(f"area 的 radius 必须大于 0，收到 {radius}")
    nested = params.get("effects")
    if not isinstance(nested, list) or not nested:
        raise EffectError("area 需要非空的 effects 列表（里面写真正要生效的效果）")

    center = cell_xy(ctx.state.board, ctx.target_cell)
    targets = sorted(units_within(ctx.state, center, radius, kind=None), key=lambda u: u.id)
    if not targets:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=ctx.target_cell,
            op="area",
            note=f"落点 {ctx.target_cell} 半径 {radius:g} 米内没有单位",
        )
        return

    for target in targets:
        child = EffectContext(
            state=ctx.state,
            target_cell=target.cell,
            caster=ctx.caster,
            target_unit=target,
            skill=ctx.skill,
            rng=ctx.rng,
            book=ctx.book,
            templates=ctx.templates,
            power_scale=ctx.power_scale,
            origin_xy=center,
        )
        execute_effects(child, nested)


@register_op("displace")
def _displace(ctx: EffectContext, params: dict[str, Any]) -> None:
    """推 / 拉：把目标沿"原点 → 目标"的方向挪 `distance` 米。

    - `mode`：`push`（远离原点）或 `pull`（靠近原点），默认 `push`
    - `distance`：基础距离（米），会被目标的 **位移抗性** 缩短：
      `实际 = 距离 × (1 − 抗性/100)`，100 抗性 = 纹丝不动（地块就是这个）
    - 原点：范围技能是落点中心（`ctx.origin_xy`），单体技能是施法者位置

    位移本身**不扣行动力**，且会触发光环进入（推进火里就着火）。
    """
    from . import actions as actions_mod   # 局部导入：actions 依赖 effects，不能顶层互引

    unit = _require_unit(ctx, "displace")
    if unit is None:
        return
    mode = str(params.get("mode", "push"))
    if mode not in ("push", "pull"):
        raise EffectError(f"displace 的 mode 只能是 push/pull，收到 {mode!r}")
    distance = float(_require_param(params, "distance", "displace"))
    if distance <= 0:
        raise EffectError(f"displace 的 distance 必须大于 0，收到 {distance}")

    resist = float(getattr(unit, "displace_resist", 0.0).value)
    resist = max(0.0, min(100.0, resist))
    effective = distance * (1.0 - resist / 100.0)
    if effective <= 1e-6:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="displace",
            note=f"{unit.name or unit.id} 位移抗性 {resist:.0f}%，纹丝不动",
        )
        return

    here = unit_xy(ctx.state.board, unit)
    if here is None:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="displace",
            note="目标不在棋盘上，位移落空",
        )
        return

    origin = ctx.origin_xy
    if origin is None:
        if ctx.caster is None:
            raise EffectError("displace 没有原点：既不在范围效果里，也没有施法者")
        origin = unit_xy(ctx.state.board, ctx.caster)
        if origin is None:
            raise EffectError("displace 的施法者不在棋盘上，算不出方向")

    dx = here[0] - origin[0]
    dy = here[1] - origin[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="displace",
            note=f"{unit.name or unit.id} 正好在原点，没有方向可推",
        )
        return

    sign = 1.0 if mode == "push" else -1.0
    dest = (
        here[0] + dx / length * effective * sign,
        here[1] + dy / length * effective * sign,
    )
    result = actions_mod.displace_to(ctx.state, unit.id, dest[0], dest[1], book=ctx.book)
    if not result:
        ctx.log(
            kind=KIND_SYSTEM,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="displace",
            note=f"{unit.name or unit.id} 没被移动：{result.reason}",
        )


@register_op("death_check")
def _death_check(ctx: EffectContext, params: dict[str, Any]) -> None:
    unit = _require_unit(ctx, "death_check")
    if unit is None:
        return
    rule_id = _require_param(params, "rule", "death_check")
    rule = ctx.rulebook.get(rule_id)
    if rule is None:
        # 不静默成功，也不假装判过：留一条明确的"未实现"。
        ctx.log(
            kind=KIND_CHECK,
            actor=ctx.caster_name,
            action=ctx.skill_name,
            target=unit.id,
            op="death_check",
            note=f"判定规则 {rule_id!r} 尚未实现（P6），本次未判定",
            rule=rule_id,
            skipped=True,
        )
        return
    rule(ctx)


@register_op("log")
def _log(ctx: EffectContext, params: dict[str, Any]) -> None:
    text = str(params.get("text", ""))
    ctx.log(
        kind=KIND_SYSTEM,
        actor=ctx.caster_name,
        action=ctx.skill_name,
        target=ctx.target_cell,
        op="log",
        note=text,
    )


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #


def _collect_reactions(ctx: "EffectContext") -> list[dict[str, Any]]:
    """收集本次命中会"办事"的反应：**地块标签 + 目标角色标签**。

    例：草地有「易燃物」，被火焰打中那一格就该着火；角色有「潮湿」，
    被火焰打中就该蒸发——两者走同一条通道，只是作用对象不同。

    每条反应带 `source`（"cell" / "unit"），日志里能分清是谁被触发了。
    """
    book = getattr(ctx, "book", None)
    if book is None or not ctx.target_cell:
        return []
    entries: list[dict[str, Any]] = []

    def add_from(owner: Any, source: str) -> None:
        for ref in owner:
            tag_def = book.get(ref.id)
            if tag_def is None or not tag_def.reactions:
                continue
            for reaction in tag_def.reactions:
                entries.append(
                    {"tag": tag_def, "reaction": reaction, "fired": False, "source": source}
                )

    add_from(ctx.state.cell_tags.get(ctx.target_cell, []), "cell")
    if ctx.target_unit is not None:
        add_from(ctx.target_unit.tags.values(), "unit")
    return entries


def execute_effects(
    ctx: EffectContext,
    effects: list[dict[str, Any]],
    *,
    allow_reactions: bool = True,
) -> None:
    """按顺序执行效果链。

    目标在链中途失去战斗能力时，**剩余效果全部跳过**（GAP-05）。这条是有意的：
    对尸体继续加中毒、继续改抗性，日志会变得荒谬，而且没有玩法意义。
    """
    # 修正阶段在循环之外收集一次：本次命中里，目标身上的标签是固定的。
    target_hooks = collect_modifiers(ctx)
    # 出手方的标签（虚弱 / 攀爬）：改的是"我这一下能打出多少"
    caster_hooks = collect_modifiers(ctx, timing="on_outgoing_skill")
    # 地块反应同样收集一次，但"是否触发"要等每一段效果算完才知道。
    reactions = _collect_reactions(ctx) if allow_reactions else []

    for index, effect in enumerate(effects):
        if not isinstance(effect, dict):
            raise EffectError(f"第 {index} 个效果不是字典: {effect!r}")
        op_name = effect.get("op")
        if not isinstance(op_name, str):
            raise EffectError(f"第 {index} 个效果缺少字符串 op: {effect!r}")

        handler = OP_REGISTRY.get(op_name)
        if handler is None:
            raise EffectError(
                f"未知效果 op {op_name!r}（第 {index} 个）。已注册的: {ops()}"
            )

        if ctx.target_unit is not None and not ctx.target_unit.standing:
            ctx.log(
                kind=KIND_SYSTEM,
                actor=ctx.caster_name,
                action=ctx.skill_name,
                target=ctx.target_unit.id,
                op=op_name,
                note="目标已失去战斗能力，跳过剩余效果",
                skipped=True,
                skipped_from=index,
            )
            return

        # 参数修正：目标标签（如"亡灵怕火"）在这里改数值，处理器只看结果。
        # 顺序：先按自身状态打折（我挥不动），再按对方特性调整（他怕火）
        prepared = apply_modifiers(ctx, effect, caster_hooks)
        prepared = apply_modifiers(ctx, prepared, target_hooks)
        handler(ctx, prepared)

        # 效果生效之后检查地块反应：这一步是"办别的事"，不是改参数。
        # 同一块地的同一条反应，一次施放里只触发一次（多段火焰不该反复点火）。
        for entry in reactions:
            if entry["fired"]:
                continue
            if not condition_matches(ctx, entry["reaction"].get("when"), prepared):
                continue
            entry["fired"] = True
            tag_def = entry["tag"]
            ctx.log(
                kind=KIND_SYSTEM,
                actor=ctx.caster_name,
                action=ctx.skill_name,
                target=ctx.target_cell,
                op="reaction",
                note=f"标签「{tag_def.label or tag_def.id}」被触发（{entry['source']}）",
                tag=tag_def.id,
                source=entry["source"],
            )
            execute_effects(ctx, entry["reaction"]["effects"], allow_reactions=False)
