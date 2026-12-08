"""运行时增删单位：召唤（spawn）与离场（despawn）。

为什么单独一个模块
-----------------
`state.place()` 只做"把已经建好的单位放上棋盘"，它不管"id 从哪来、站位会不会
和别人重叠、日志怎么写"。那三件事是**规则**，不是状态容器的职责。

和 `state.place()` 的区别
-------------------------
`place()` 拒绝"一格一人"（那是编辑器/建局时的假设）。连续坐标下同一格可以站
好几个人（D1 / `84f550b`），召唤物就常常落在施法者同一格里，所以这里**直接**
写进 `state.units`，只守一条真正重要的规则：**中心间距 ≥ `MIN_UNIT_GAP`**。

召唤物进不进本轮行动顺序
-----------------------
**不进**。本轮顺序在 `begin_round` 就排好了，中途插人会打乱 `turn_index` 和
撤销语义。下一次 `begin_round` 它自然会被排进去（它还站着，就是参战方）。
"""

from __future__ import annotations

import math

from .geometry import MIN_UNIT_GAP, cell_xy, unit_xy
from .journal import KIND_SYSTEM
from .unit import Unit, UnitTemplate

__all__ = ["SummonError", "next_uid", "spawn", "despawn"]


class SummonError(RuntimeError):
    """召唤/离场做不下去。属于"这一下不成立"，不是程序 bug。"""


def next_uid(state, prefix: str = "summon") -> str:
    """给召唤物起一个没被占用的 id（`summon1`、`summon2`…）。"""
    i = 1
    while f"{prefix}{i}" in state.units:
        i += 1
    return f"{prefix}{i}"


def _insert_after(state, unit: Unit, after: Unit) -> None:
    """把 `unit` 插进本轮的 `turn_order`，紧跟在 `after` 后面。

    两件事必须一起做，否则会"跳过一个人"或"自己重复行动"：
    1. 插在 `after` 的下一位；
    2. 如果插入点不在当前位置之后（`after` 已经行动过了），`turn_index` 要 +1，
       让"当前行动者"仍然指向同一个人。
    """
    order = state.turn_order
    if not order or after.id not in order:
        return
    pos = order.index(after.id) + 1
    order.insert(pos, unit.id)
    if pos <= state.turn_index:
        state.turn_index += 1


def spawn(
    state,
    template: UnitTemplate,
    cell_id: str,
    *,
    side: str,
    pos: tuple[float, float] | None = None,
    uid: str | None = None,
    ignore: tuple[Unit, ...] = (),
    book=None,
    after: Unit | None = None,
) -> Unit:
    """在 `cell_id`（默认格心）生成一个单位。

    `ignore` 里的单位不参与"太近"检查——召唤自己的召唤物时要把施法者排除，
    否则"从脚边冒出来"永远失败。
    `book` 给了才会结算"凭空出现即进入光环"（见 `auras.on_moved`）。
    `after` 给了就把新单位**插到它后面**，本回合接着行动（用户 2026-12-08 定）；
    地块召唤物不插队（它们下一轮才动）。
    """
    if cell_id not in state.board:
        raise SummonError(f"召唤位置 {cell_id!r} 不存在")

    xy = (float(pos[0]), float(pos[1])) if pos is not None else cell_xy(state.board, cell_id)
    ignored = {u.id for u in ignore if u is not None}
    for other in state.units.values():
        if not other.standing or other.id in ignored:
            continue
        # 地块不挡路（和 `actions.move_to` 同一条口径），所以也不挡召唤
        if getattr(other, "kind", "combatant") != "combatant":
            continue
        other_xy = unit_xy(state.board, other)
        if other_xy is None:
            continue
        if math.dist(other_xy, xy) < MIN_UNIT_GAP:
            raise SummonError(
                f"离 {other.name or other.id} 太近（至少 {MIN_UNIT_GAP} 米），召唤点被占了"
            )

    unit = Unit.from_template(template, uid or next_uid(state), side=side, cell=None)
    unit.cell = cell_id
    unit.pos = xy
    unit.standing = True
    state.units[unit.id] = unit
    state.validate()

    # 插到召唤者后面：本回合接着行动（地块召唤物不插队，下一轮再排）
    if after is not None and getattr(unit, "kind", "combatant") == "combatant":
        _insert_after(state, unit, after)

    # 凭空出现 = 所有覆盖到它的光环都算"进入"
    from .auras import on_moved

    on_moved(state, unit, before=None, after=xy, book=book)

    state.journal.add(
        round_no=state.round_no,
        kind=KIND_SYSTEM,
        actor=unit.id,
        target=cell_id,
        op="summon",
        after=unit.id,
        note=(
            f"召唤出 {unit.name or unit.id}（{side}）"
            f"在 {cell_id}（{xy[0]:.1f},{xy[1]:.1f} 米）"
        ),
    )
    return unit


def despawn(state, unit_id: str) -> Unit:
    """把一个单位从棋盘和状态里彻底删掉（不是"失去战斗能力"）。

    注意：删掉之后 `turn_order` 里也不能再留着它，否则 `validate()` 会报
    "行动顺序里有不存在的角色"；同时要把 `turn_index` 往前挪一格，否则会跳过一个
    本该行动的人。
    """
    unit = state.unit(unit_id)   # 不存在时由 state.unit 抛 KeyError（显式）

    if unit_id in state.turn_order:
        idx = state.turn_order.index(unit_id)
        state.turn_order.remove(unit_id)
        if idx < state.turn_index:
            state.turn_index -= 1
    if state.active_unit_id == unit_id:
        state.active_unit_id = None
    if state.turn_started_for == unit_id:
        state.turn_started_for = None

    unit.standing = False
    unit.cell = None
    del state.units[unit_id]
    state.validate()

    state.journal.add(
        round_no=state.round_no,
        kind=KIND_SYSTEM,
        actor=unit_id,
        op="despawn",
        before=unit_id,
        note=f"{unit.name or unit_id} 离场（从棋盘移除）",
    )
    return unit
