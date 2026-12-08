"""动作：移动与施法。规则层的"做"——校验通过之后真正改状态。

分工
----
- `skill.check_target`  回答"能不能打"（P4-a）
- `effects.execute_effects` 回答"打出去发生什么"（P4-b）
- 本模块负责中间的管道：扣行动力、建上下文、写动作头日志、收尾校验

为什么动作要单独一层，而不是让调用方自己扣 AP 再调效果
----------------------------------------------------
"扣了 AP 但效果没执行"和"效果执行了但没扣 AP"是两种很难察觉的状态不一致。
把这段收在一个函数里，调用方只有"成功"和"失败（什么都没发生）"两种结局。
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from . import checks as _checks  # noqa: F401  导入即注册默认判定规则（execution / mind_shatter）
from .effects import EffectContext, execute_effects
from .journal import KIND_ACTION
import math

from .geometry import MIN_UNIT_GAP, PIXELS_PER_METER, unit_xy
from .skill import Skill, check_target, distance_m
from .state import GameState
from .tags import ACTION_COST_ADD_CAP, TagBook, action_cost_add_of
from .unit import Unit, UnitTemplate

# 两个单位中心的最小间距（米）：再近就算重叠。
# 定义在 geometry（`summon.py` 也要用，而 summon 不能反过来 import 本模块），
# 这里只是转发，让 `actions.MIN_UNIT_GAP` 这个老名字继续可用。
__all__ = [
    "ActionResult",
    "MOVE_COST_ADD_CAP",
    "MIN_UNIT_GAP",
    "move",
    "use_skill",
    "move_cost",
    "skill_cost",
    "move_to",
    "displace_to",
]

# 两个单位中心的最小间距（米）：再近就算重叠。
# 定义在 geometry（`summon.py` 也要用，且不能反过来 import 本模块），这里只做转发，
# 保持 `actions.MIN_UNIT_GAP` 这个老名字还能用。

# 走一格**最多**比基础多花几点行动力。
# 雪原（减速 +1、寒冷 +1）正好用满 → 3AP/格，这已经是"疼但还能走"的上限。
# 不封顶的话，减速 + 寒冷 + 泥泞就是 4AP/格，3AP 的单位站上去等于被钉死，
# 负反馈过强而且玩家看不出是哪条标签造成的。
MOVE_COST_ADD_CAP = ACTION_COST_ADD_CAP


def move_cost(unit: Unit, book: TagBook | None = None) -> int:
    """走一格要花几点行动力。

    基础 1，加上两条来源的 `stacks` 加权和：`move_cost_add`（只管移动，如「减速」）
    与 `action_cost_add`（连技能一起加价，如「寒冷」）。加总封顶 `MOVE_COST_ADD_CAP`，
    所以最多 3AP/格。负值同样夹到 0，不会让移动变成免费或倒赚。
    """
    extra = 0
    if book is not None:
        for ref in unit.tags.values():
            tag_def = book.get(ref.id)
            if tag_def is not None:
                extra += (tag_def.move_cost_add + tag_def.action_cost_add) * max(1, ref.stacks)
    extra = max(0, min(extra, MOVE_COST_ADD_CAP))
    return 1 + extra


def skill_cost(unit: Unit, skill: Skill, book: TagBook | None = None) -> int:
    """放一个技能要花几点行动力 = 技能自己的 `ap_cost` + 标签加价（如「寒冷」+1）。"""
    return skill.ap_cost + action_cost_add_of(unit, book)


@dataclass(frozen=True, slots=True)
class ActionResult:
    """动作结果。`ok` 为假时 `reason` 是可以直接显示给玩家的原因。"""

    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _fail(reason: str) -> ActionResult:
    return ActionResult(False, reason)


def _enter_auras(state, unit: Unit, before, after, book: TagBook | None) -> None:
    """位置变了之后结算"进入光环"。局部导入避免 actions ↔ auras 顶层成环。"""
    from .auras import on_moved

    on_moved(state, unit, before=before, after=after, book=book)


_OK = ActionResult(True)


def move(
    state: GameState,
    unit_id: str,
    dest_cell: str,
    *,
    book: TagBook | None = None,
) -> ActionResult:
    """走一格。消耗 `move_cost()` 点行动力（通常 1）。"""
    try:
        unit = state.unit(unit_id)
    except KeyError:
        return _fail(f"角色 {unit_id!r} 不存在")

    if not unit.standing:
        return _fail(f"{unit.name or unit.id} 已失去战斗能力，无法行动")
    if unit.cell is None:
        return _fail(f"{unit.name or unit.id} 不在棋盘上")
    if dest_cell not in state.board:
        return _fail(f"目标格 {dest_cell!r} 不存在")
    if dest_cell == unit.cell:
        return _fail("已经在该格上了")

    if not state.board.is_adjacent(unit.cell, dest_cell):
        return _fail("只能移动到相邻的格")
    occupant = state.unit_at(dest_cell)
    if occupant is not None:
        return _fail(f"目标格已被 {occupant.name or occupant.id} 占据")
    cost = move_cost(unit, book)
    if unit.ap < cost:
        return _fail(f"行动力不足：移动需要 {cost}，现有 {int(unit.ap)}")

    origin = unit.cell
    origin_xy = unit_xy(state.board, unit)
    unit.add_ap(-cost)
    unit.cell = dest_cell
    # 位置也要跟着走：`unit_xy` 优先读 pos，只改 cell 会让"人没动"
    center = state.board.cell(dest_cell).center
    unit.pos = (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)
    _enter_auras(state, unit, origin_xy, unit.pos, book)
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_ACTION,
        actor=unit.id,
        action="move",
        target=dest_cell,
        before=origin,
        after=dest_cell,
        note=f"消耗 {cost} 行动力，剩余 {int(unit.ap)}",
    )
    state.validate()
    return _OK


def use_skill(
    state: GameState,
    caster_id: str,
    skill: Skill,
    target_cell: str,
    *,
    rng: random.Random | None = None,
    book: TagBook | None = None,
    templates: dict[str, UnitTemplate] | None = None,
) -> ActionResult:
    """对 `target_cell` 施放技能。失败时状态完全不变。

    `book` 是标签定义表。给了它，目标身上的标签才能修正技能参数；
    不给就是"纯净模式"，只有技能本身的数值生效。
    `templates` 是单位模板表，只有召唤类技能（`summon`）需要。
    """
    check = check_target(state, caster_id, skill, target_cell, book=book)
    if not check:
        return _fail(check.reason)

    caster = state.unit(caster_id)
    target_unit = state.unit_at(target_cell)

    cost = skill_cost(caster, skill, book)
    caster.add_ap(-cost)
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_ACTION,
        actor=caster_id,
        action="use_skill",
        target=target_cell,
        note=(
            f"{skill.name or skill.id}，消耗 {cost} 行动力，"
            f"剩余 {int(caster.ap)}"
        ),
        skill=skill.id,
        ap_cost=cost,
        target_unit=target_unit.id if target_unit is not None else "",
    )

    # 距离衰减：只对声明了 reach 的技能生效
    scale = 1.0
    if skill.reach is not None:
        scale = skill.power_scale(distance_m(state, caster, target_cell))

    ctx = EffectContext(
        state=state,
        target_cell=target_cell,
        caster=caster,
        target_unit=target_unit,
        skill=skill,
        rng=rng if rng is not None else random.Random(),
        book=book,
        templates=templates,
        power_scale=scale,
    )
    execute_effects(ctx, skill.effects)
    state.validate()
    return _OK


def displace_to(
    state: GameState,
    unit_id: str,
    x: float,
    y: float,
    *,
    book: TagBook | None = None,
) -> ActionResult:
    """**被迫移动**：把单位挪到 (x, y) 附近。

    和 `move_to` 的三处区别（都是有意的）：
    1. **不扣行动力**——被打飞不该由被推的人付代价；
    2. **夹在棋盘内**——推出场外没有意义（`board.bounds()`）；
    3. **滑动避让**——目标点被别人挡住时，沿来路往回缩，能推多远推多远；
       缩回原点就是"推不动"，显式失败。

    位置变了照样走 `_enter_auras`：把人推进熔岩/泥沼会立刻上标签。
    """
    try:
        unit = state.unit(unit_id)
    except KeyError:
        return _fail(f"角色 {unit_id!r} 不存在")
    if not unit.standing:
        return _fail(f"{unit.name or unit.id} 已失去战斗能力，无法被移动")
    here = unit_xy(state.board, unit)
    if here is None:
        return _fail(f"{unit.name or unit.id} 不在棋盘上")

    min_x, min_y, max_x, max_y = state.board.bounds()
    target = (
        min(max(float(x), min_x / PIXELS_PER_METER), max_x / PIXELS_PER_METER),
        min(max(float(y), min_y / PIXELS_PER_METER), max_y / PIXELS_PER_METER),
    )
    if math.dist(here, target) < 1e-6:
        return _fail("没有被推动")

    point = _free_spot_on_the_way(state, unit, here, target)
    if point is None:
        return _fail("被挡住，推不动")

    moved = math.dist(here, point)
    unit.pos = point
    nearest = min(
        state.board.cells.values(),
        key=lambda c: math.dist(
            (c.center[0] / PIXELS_PER_METER, c.center[1] / PIXELS_PER_METER), point
        ),
    )
    unit.cell = nearest.id
    _enter_auras(state, unit, here, point, book)
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_ACTION,
        actor=unit.id,
        action="displace",
        target=f"{point[0]:.1f},{point[1]:.1f}",
        before=f"{here[0]:.1f},{here[1]:.1f}",
        after=f"{point[0]:.1f},{point[1]:.1f}",
        note=f"被移动 {moved:.2f} 米（目标 {(math.dist(here, target)):.2f} 米，被挡就少走）",
    )
    state.validate()
    return _OK


def _free_spot_on_the_way(state, unit: Unit, here, target):
    """从 `target` 沿来路往回找第一个"不挤"的点；找不到就返回 None。"""
    span = math.dist(here, target)
    steps = max(1, int(span / 0.1))
    for i in range(steps, -1, -1):
        t = i / steps
        point = (here[0] + (target[0] - here[0]) * t, here[1] + (target[1] - here[1]) * t)
        if _spot_free(state, unit, point):
            return point
    return None


def _spot_free(state, unit: Unit, point: tuple[float, float]) -> bool:
    for other in state.units.values():
        if other.id == unit.id or not other.standing:
            continue
        if getattr(other, "kind", "combatant") != "combatant":
            continue      # 地块不挡路，也不挡位移
        other_xy = unit_xy(state.board, other)
        if other_xy is not None and math.dist(other_xy, point) < MIN_UNIT_GAP:
            return False
    return True


def move_to(
    state: GameState,
    unit_id: str,
    x: float,
    y: float,
    *,
    book: TagBook | None = None,
) -> ActionResult:
    """走到连续坐标 (x, y)。**自由移动**：没有格子，按直线距离扣行动力。

    约定：1 米 = 1 点行动力。所以 5 点行动力的单位最多走 5 米，
    走多远就少多少行动力——"走位 vs 出手"是同一个池子的取舍。

    暂时不做障碍和绕路：直线可达。地块标签仍按"最近的格"算（格是区域，不是位置）。
    """
    try:
        unit = state.unit(unit_id)
    except KeyError:
        return _fail(f"角色 {unit_id!r} 不存在")

    if not unit.standing:
        return _fail(f"{unit.name or unit.id} 已失去战斗能力，无法行动")
    here = unit_xy(state.board, unit)
    if here is None:
        return _fail(f"{unit.name or unit.id} 不在棋盘上")

    target = (float(x), float(y))
    gap = math.dist(here, target)
    if gap < 1e-6:
        return _fail("已经在该位置上了")

    # 每米行动力：基础 1，标签可以加价（「攀爬中」+2 → 每米 3 点）
    per_meter = float(move_cost(unit, book))
    cost = round(gap * per_meter, 2)
    if unit.ap < cost:
        return _fail(
            f"行动力不足：{gap:.1f} 米 × {per_meter:g}/米 = {cost:.1f}，现有 {unit.ap:.1f}"
        )

    # 地块不挡路：它自己移动时也不受"离别人 0.7 米"约束（地形可以和人重叠）
    if getattr(unit, "kind", "combatant") == "combatant":
        for other in state.units.values():
            if other.id == unit.id or not other.standing:
                continue
            if getattr(other, "kind", "combatant") != "combatant":
                continue          # 区域不挡路
            other_xy = unit_xy(state.board, other)
            if other_xy is None:
                continue
            if math.dist(other_xy, target) < MIN_UNIT_GAP:
                return _fail(f"离 {other.name or other.id} 太近（至少 {MIN_UNIT_GAP} 米）")

    origin_cell = unit.cell
    unit.add_ap(-cost)
    unit.pos = target

    nearest = min(
        state.board.cells.values(),
        key=lambda c: math.dist(
            (c.center[0] / PIXELS_PER_METER, c.center[1] / PIXELS_PER_METER), target
        ),
    )
    unit.cell = nearest.id
    _enter_auras(state, unit, here, target, book)

    state.journal.add(
        round_no=state.round_no,
        kind=KIND_ACTION,
        actor=unit.id,
        action="move_to",
        target=f"{target[0]:.1f},{target[1]:.1f}",
        before=origin_cell,
        after=nearest.id,
        note=f"自由移动 {gap:.2f} 米（{per_meter:g}/米），消耗 {cost:.1f} 行动力，剩余 {unit.ap:.1f}",
    )
    state.validate()
    return _OK