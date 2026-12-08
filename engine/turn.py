"""回合流程：行动顺序、回合推进、行动力刷新、钩子触发。

一轮（round）的结构
------------------
1. `begin_round`：排序（先攻降序，相同按上阵顺序）、行动力回满、指针归零。
2. 对每个角色：
   - `begin_turn`：跑回合开始钩子（自身标签 → 所在地块标签），**幂等**
   - 角色行动（移动 / 施法，见 actions.py）
   - `end_turn`：跑回合结束钩子、倒计时、推进到下一个
3. `end_round`：地块标签倒计时 -1。

为什么要有 `begin_turn` 这个单独的调用
------------------------------------
钩子（中毒等）必须在"这个角色自己的回合开始"结算一次且只结算一次。
如果把钩子塞进 `current_unit()`，那么只要有人再问一次"现在轮到谁"，
中毒就会多扣一次——这种 bug 极难发现，日志里只表现为"多掉了几点血"。

所以：
- `current_unit()` **纯读**（只跳过已失去战斗能力者，不产生任何效果）
- `begin_turn()` 负责跑钩子，并用 `state.turn_started_for` 保证幂等

钩子可选
--------
`book` 参数是标签定义表（tags.TagBook）。为 None 时完全不跑钩子——
这让 P1~P4 的老测试不用改一行，也方便"纯净模式"下单独验证别的机制。
"""

from __future__ import annotations

import random

from .hooks import run_cell_expire, run_expire, run_turn_end, run_turn_start
from .auras import refresh_auras
from .journal import KIND_TURN
from .state import GameState, StateError
from .tags import TagBook
from .unit import Unit

__all__ = [
    "INITIATIVE_ROLL_MAX",
    "build_order",
    "order_and_rolls",
    "roll_initiative",
    "refresh_ap",
    "begin_round",
    "current_unit",
    "begin_turn",
    "end_turn",
    "is_round_over",
    "finish_round",
    "end_round",
]

# 每轮开始时给每个角色掷的点数上限：先攻 + 0–10。
INITIATIVE_ROLL_MAX = 10
# 平手重掷的最多轮数。正常情况一两次就分开了，这只是防死循环的兜底。
TIE_REROLL_LIMIT = 20


def roll_initiative(state: GameState, rng: random.Random) -> dict[str, float]:
    """给每个存活角色掷 0–`INITIATIVE_ROLL_MAX` 加到先攻上，平手重掷。

    返回 `{角色 id: 总值}`。重掷最多 `TIE_REROLL_LIMIT` 轮；仍未分开就交给
    上阵顺序（`sorted` 是稳定排序）。
    """
    # 区域不进行动顺序：它不是"轮到谁"，它是每轮开场自己结算
    standing = [
        u for u in state.units.values()
        if u.standing and getattr(u, "kind", "combatant") == "combatant"
    ]
    totals = {u.id: u.initiative.value + rng.randint(0, INITIATIVE_ROLL_MAX) for u in standing}
    for _ in range(TIE_REROLL_LIMIT):
        buckets: dict[float, list[str]] = {}
        for uid, total in totals.items():
            buckets.setdefault(total, []).append(uid)
        tied = [uids for uids in buckets.values() if len(uids) > 1]
        if not tied:
            break
        for uids in tied:
            for uid in uids:
                totals[uid] = (
                    state.units[uid].initiative.value + rng.randint(0, INITIATIVE_ROLL_MAX)
                )
    return totals


def _participates(unit: Unit) -> bool:
    """会进行动顺序的：战斗员和区域单位。其它 kind 不进。"""
    return getattr(unit, "kind", "combatant") in ("combatant", "zone")


def order_and_rolls(
    state: GameState, rng: random.Random | None = None
) -> tuple[list[str], dict[str, float] | None]:
    """出手顺序 +（可选）这轮的掷骰结果。`rng` 为 None 时不掷骰、纯按先攻。

    地块单位也进顺序（2026-12-08 改）：它们有自己的回合，但没有选择——
    轮到它时 `auras.refresh_auras` 把范围内人的标签续期一遍，然后自动结束。

    排序键 `(-先攻, 类, patch, id)`：
    - 区域**不掷骰**（先攻写在数据里），所以同 patch 的成员必然连在一起；
    - 同先攻时战斗员排在区域前面（人的行为先于地形结算），这是新规则，写在 §3。
    """
    standing = [
        u for u in state.units.values() if u.standing and _participates(u)
    ]
    if rng is not None:
        totals = roll_initiative(state, rng)          # 只给战斗员掷
        for u in standing:
            totals.setdefault(u.id, u.initiative.value)
    else:
        totals = {u.id: u.initiative.value for u in standing}

    # 一片地的先攻 = 成员里的最高值；排序时整片用同一个值，保证相邻
    patch_init: dict[str, float] = {}
    for u in standing:
        p = getattr(u, "patch", "")
        if p:
            patch_init[p] = max(patch_init.get(p, float("-inf")), u.initiative.value)

    def key(u: Unit) -> tuple[float, int, str, str]:
        p = getattr(u, "patch", "")
        if p:
            return (-patch_init[p], 1, p, u.id)
        return (-totals[u.id], 0, "", "")

    ordered = [u.id for u in sorted(standing, key=key)]
    return ordered, (totals if rng is not None else None)


def build_order(state: GameState, *, rng: random.Random | None = None) -> list[str]:
    """本轮的出手顺序。

    - `rng` 为 None：先攻降序，同值按上阵顺序（`sorted` 是稳定排序，所以相等元素
      保持 `state.units` 的插入顺序；**不要**改成 `reverse=True`，那会翻转相等元素）。
    - `rng` 给了：先给每人掷 0–10 加到先攻上，平手重掷。所以"先攻高"是优势，
      不是保证——10 点差距在掷骰面前会被打平。

    `rng` 传不传是**有意的开关**：不传就是"不掷骰"的纯净模式（老测试靠它保持确定性），
    正式对局由 server 传 `random.Random()`。
    """
    return order_and_rolls(state, rng)[0]


def refresh_ap(unit: Unit) -> None:
    """行动力回满。"""
    unit.ap = unit.ap_max.value


def begin_round(
    state: GameState,
    *,
    rng: random.Random | None = None,
    book: TagBook | None = None,
) -> Unit | None:
    """开新一轮：轮数 +1、排序、行动力回满。

    给了 `rng` 就按"先攻 + 掷骰 0–10"排序（平手重掷），掷出的总值会写进日志；
    不给则纯按先攻（纯净模式）。

    上一轮没走完就调用会报错——这通常意味着调用方逻辑写错了，
    与其静默跳过他，不如直接暴露出来。
    """
    if state.turn_order and state.turn_index < len(state.turn_order):
        raise StateError(
            f"第 {state.round_no} 轮尚未结束（turn_index={state.turn_index}/{len(state.turn_order)}），"
            "不能开始新一轮"
        )

    state.round_no += 1
    state.turn_order, rolls = order_and_rolls(state, rng)
    state.turn_index = 0
    state.turn_started_for = None
    state.round_closed = False
    for uid in state.turn_order:
        refresh_ap(state.units[uid])

    note = f"第 {state.round_no} 轮开始，行动顺序：{'、'.join(state.turn_order) or '无'}"
    detail: dict[str, object] = {"order": list(state.turn_order)}
    if rolls is not None:
        detail["rolls"] = {uid: rolls[uid] for uid in state.turn_order}
        spreads = "、".join(
            f"{uid} {_fmt(state.units[uid].initiative.value)}+"
            f"{_fmt(rolls[uid] - state.units[uid].initiative.value)}={_fmt(rolls[uid])}"
            for uid in state.turn_order
        )
        note += f"（先攻掷骰：{spreads}）"
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_TURN,
        action="round_start",
        note=note,
        **detail,
    )
    return current_unit(state)


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def current_unit(state: GameState) -> Unit | None:
    """当前该行动的角色。**纯读**：跳过已失去战斗能力的，不跑任何钩子。"""
    while state.turn_index < len(state.turn_order):
        uid = state.turn_order[state.turn_index]
        unit = state.units.get(uid)
        if unit is None or not unit.standing:
            # 失去战斗能力的角色从顺序里跳过，但不从 turn_order 里删——
            # 删掉会让 turn_index 指向错位，撤销时也对不上。
            state.turn_index += 1
            continue
        state.active_unit_id = uid
        return unit
    state.active_unit_id = None
    return None


def begin_turn(
    state: GameState,
    book: TagBook | None = None,
) -> Unit | None:
    """当前角色的回合开始：跑钩子。**幂等**，同一个角色重复调用只结算一次。

    返回该角色；若它被持续伤害打死，则自动推进到下一个。
    """
    unit = current_unit(state)
    if unit is None:
        return None
    if state.turn_started_for == unit.id:
        return unit

    state.turn_started_for = unit.id
    if book is not None:
        run_turn_start(state, unit, book)
        if not unit.standing:
            # 不能调 end_turn：那会先 current_unit() 跳过死者、拿到下一个角色，
            # 然后给"下一个角色"跑回合结束钩子并推进索引 —— 等于吞掉它整个回合。
            state.journal.add(
                round_no=state.round_no,
                kind=KIND_TURN,
                actor=unit.id,
                action="turn_start",
                note=f"{unit.name or unit.id} 在回合开始时失去战斗能力，跳过其行动",
            )
            if state.turn_index < len(state.turn_order):
                state.turn_index += 1
            state.turn_started_for = None
            return current_unit(state)

    # 光环：轮到我，就让我周围感受一下我。
    # 地块单位的"技能"就是它的光环，所以这条对战斗员和地块是同一条路。
    # 光环：轮到我，就把周围人的标签**续期**一次（进入时已经上过了）。
    # 地块单位的"技能"就是它的光环，所以这条对战斗员和地块是同一条路。
    refresh_auras(state, unit, book)
    return unit


def end_turn(
    state: GameState,
    book: TagBook | None = None,
) -> Unit | None:
    """结束当前角色的行动：跑回合结束钩子、倒计时、推进。"""
    unit = current_unit(state)
    if unit is None:
        return None

    if unit.standing:
        if book is not None:
            run_turn_end(state, unit, book)
        # 倒计时：标签到期移除、数值修正器到期移除
        expired_tags = unit.tick_tags()
        # 到期那一刻的钩子要在"标签已经摘掉"之后跑：它表达的是"这东西没了"，
        # 所以效果里不能再指望身上还挂着这个标签（见 hooks.run_expire）
        if book is not None and expired_tags:
            run_expire(state, unit, book, expired_tags)
        expired_mods: list[str] = []
        for stat in (unit.resist, unit.initiative, unit.ap_max):
            expired_mods.extend(stat.tick())
        unit.clamp_ap()
        if expired_tags or expired_mods:
            state.journal.add(
                round_no=state.round_no,
                kind=KIND_TURN,
                actor=unit.id,
                action="turn_end",
                note="到期：" + "、".join(expired_tags + expired_mods),
                tags=expired_tags,
                modifiers=expired_mods,
            )

    if state.turn_index < len(state.turn_order):
        state.turn_index += 1
    # 同一片地（同 patch）共用一个行动槽：一片结算完，跳过它剩下的成员。
    # 排序键已经把同 patch 排在一起，所以这里只需往后吃掉同 patch 的那几个。
    patch = getattr(unit, "patch", "")
    if patch:
        while state.turn_index < len(state.turn_order):
            nxt = state.units.get(state.turn_order[state.turn_index])
            if nxt is None or getattr(nxt, "patch", "") != patch:
                break
            state.turn_index += 1
    state.turn_started_for = None
    return current_unit(state)


def is_round_over(state: GameState) -> bool:
    """本轮是否已经走完。只读判断，不会推进索引。"""
    for uid in state.turn_order[state.turn_index:]:
        unit = state.units.get(uid)
        if unit is not None and unit.standing:
            return False
    return True


def finish_round(state: GameState) -> None:
    """强制结束本轮（放弃剩余角色的行动）。

    用于"推演模式"下手动跳过，或胜负已定时的收尾。
    注意它**不做**地块标签倒计时——那属于 `end_round`。
    """
    state.turn_index = len(state.turn_order)
    state.active_unit_id = None
    state.turn_started_for = None


def end_round(state: GameState, book: TagBook | None = None) -> dict[str, list[str]]:
    """收尾一轮：地块标签倒计时 -1，返回 {格id: [到期标签]}。

    地块没有"自己的回合"，只能挂在轮边界上（见 docs/04-mechanics.md §10）。
    给了 `book` 才会跑地块标签的 `on_expire`（和角色标签同一套语义：
    "时间到了"才触发，"被技能移除"不触发）。
    """
    if not is_round_over(state):
        raise StateError(
            f"第 {state.round_no} 轮还有角色未行动，不能收尾"
        )
    if state.round_closed:
        # 幂等：重复收尾不能让地块标签多扣一次。
        return {}
    state.round_closed = True
    expired = state.tick_cell_tags()
    if expired:
        state.journal.add(
            round_no=state.round_no,
            kind=KIND_TURN,
            action="round_end",
            note="地块标签到期：" + "、".join(f"{k}({','.join(v)})" for k, v in expired.items()),
            expired=expired,
        )
        if book is not None:
            run_cell_expire(state, book, expired)
    return expired
