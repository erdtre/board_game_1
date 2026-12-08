"""钩子编排：把"谁的回合开始/结束"翻译成"跑哪些标签的效果"。

为什么单独一层
--------------
`tags.py` 只存定义（纯数据），`effects.py` 只会跑效果链（不知道"时机"）。
把两者接起来这件事放这里，回合流程（turn.py）就不用了解标签的内部结构，
以后要加 `on_move`、`on_death` 之类的新时机，只改这个文件。

顺序是定死的
------------
同一次结算里：
1. 先角色自身标签，按标签 id 的字典序；
2. 再所在地块的标签，按标签 id 的字典序。

不这么定的话，"先被火海烧还是先被中毒"就取决于字典插入顺序，
同样的存档读两次可能跑出不同结果，测试也没法写。
"""

from __future__ import annotations

import random
from typing import Iterable

from .effects import EffectContext, execute_effects
from .journal import KIND_SYSTEM, KIND_TURN
from .state import GameState
from .tags import TagBook
from .unit import TagRef, Unit

__all__ = [
    "run_turn_start",
    "run_turn_end",
    "run_expire",
    "run_cell_expire",
    "run_unit_hooks",
    "run_cell_hooks",
]


def _run_one_tag(
    state: GameState,
    unit: Unit,
    cell_id: str,
    ref: TagRef,
    book: TagBook,
    timing: str,
    rng: random.Random | None,
) -> int:
    """跑一个标签在某个时机上的效果，返回执行的次数（0 表示没东西可跑）。"""
    tag_def = book.get(ref.id)
    if tag_def is None:
        state.journal.add(
            round_no=state.round_no,
            kind=KIND_SYSTEM,
            actor=unit.id,
            target=cell_id,
            op=timing,
            note=f"标签 {ref.id!r} 没有定义，钩子被忽略（检查 data/tags/）",
            tag=ref.id,
        )
        return 0

    effects = tag_def.effects_at(timing)
    if not effects:
        return 0

    repeats = max(1, ref.stacks) if tag_def.scale_by_stacks else 1
    state.journal.add(
        round_no=state.round_no,
        kind=KIND_TURN,
        actor=unit.id,
        target=cell_id,
        op=timing,
        note=(
            f"标签 {tag_def.label or ref.id} 结算"
            + (f"（{ref.stacks} 层）" if repeats > 1 else "")
        ),
        tag=ref.id,
        stacks=ref.stacks,
    )
    for _ in range(repeats):
        ctx = EffectContext(
            state=state,
            target_cell=cell_id,
            caster=unit,
            target_unit=unit if unit.cell == cell_id else None,
            skill=None,
            rng=rng if rng is not None else random.Random(),
        )
        execute_effects(ctx, effects)
        if not unit.standing:
            break
    return repeats


def run_unit_hooks(
    state: GameState,
    unit: Unit,
    book: TagBook,
    timing: str,
    *,
    rng: random.Random | None = None,
) -> int:
    """角色自身标签的钩子。按标签 id 字典序。"""
    if unit.cell is None:
        return 0
    ran = 0
    for tag_id in sorted(unit.tags):
        if tag_id not in unit.tags:
            continue  # 前一个钩子可能把它清掉了
        if _run_one_tag(state, unit, unit.cell, unit.tags[tag_id], book, timing, rng):
            ran += 1
    return ran


def run_cell_hooks(
    state: GameState,
    cell_id: str,
    unit: Unit,
    book: TagBook,
    timing: str,
    *,
    rng: random.Random | None = None,
) -> int:
    """所在地块标签的钩子。按标签 id 字典序。"""
    tags: Iterable[TagRef] = sorted(state.cell_tags.get(cell_id, []), key=lambda r: r.id)
    ran = 0
    for ref in tags:
        if _run_one_tag(state, unit, cell_id, ref, book, timing, rng):
            ran += 1
    return ran


def run_turn_start(
    state: GameState, unit: Unit, book: TagBook, *, rng: random.Random | None = None
) -> None:
    """角色回合开始：先自身标签，再地块标签。"""
    if unit.cell is None:
        return
    cell_id = unit.cell
    run_unit_hooks(state, unit, book, "turn_start", rng=rng)
    if unit.cell is None:
        return  # 自身标签把他打下棋盘了
    run_cell_hooks(state, cell_id, unit, book, "turn_start", rng=rng)


def run_turn_end(
    state: GameState, unit: Unit, book: TagBook, *, rng: random.Random | None = None
) -> None:
    """角色回合结束：目前只跑自身标签的 turn_end（地块不是他的）。"""
    if unit.cell is None:
        return
    run_unit_hooks(state, unit, book, "turn_end", rng=rng)


def run_expire(
    state: GameState,
    unit: Unit,
    book: TagBook,
    expired_ids: Iterable[str],
    *,
    rng: random.Random | None = None,
) -> int:
    """标签**到期**时跑它的 `on_expire` 钩子，返回触发的标签数。

    为什么不复用 `_run_one_tag`：那个要读 `TagRef`（层数、剩余回合），可是
    `unit.tick_tags()` 是"先删后返回 id"，走到这里标签已经不在身上了。
    所以到期按**一次**结算、不乘层数——层数已经随标签一起消失了。

    被 `tag_remove` 主动移除的标签**不**走这里：那是"有人拿掉了"，不是"时间到了"。
    """
    ran = 0
    for tag_id in sorted(set(expired_ids)):
        if unit.cell is None:
            break
        tag_def = book.get(tag_id)
        if tag_def is None:
            continue
        effects = tag_def.effects_at("on_expire")
        if not effects:
            continue
        state.journal.add(
            round_no=state.round_no,
            kind=KIND_TURN,
            actor=unit.id,
            target=unit.cell,
            op="on_expire",
            note=f"标签 {tag_def.label or tag_id} 到期",
            tag=tag_id,
        )
        ctx = EffectContext(
            state=state,
            target_cell=unit.cell,
            caster=unit,
            target_unit=unit,
            skill=None,
            book=book,
            rng=rng if rng is not None else random.Random(),
        )
        execute_effects(ctx, effects)
        ran += 1
        if not unit.standing:
            break
    return ran


def run_cell_expire(
    state: GameState,
    book: TagBook,
    expired: dict[str, list[str]],
    *,
    rng: random.Random | None = None,
) -> int:
    """**地块标签**到期时的 `on_expire`，`expired` 来自 `state.tick_cell_tags()`。

    对谁生效：站在那一格上的**每个角色**各跑一次（和 `run_cell_hooks` 的
    turn_start 口径一致——"这块地发生的事，作用在站在上面的人身上"）。
    没人站着就跑一次、`target_unit=None`：`log` 这类不依赖目标的 op 照常生效，
    需要角色的 op 会由 `_require_unit` 记一条"效果落空"，不会崩。
    """
    ran = 0
    for cell_id in sorted(expired):
        for tag_id in sorted(expired[cell_id]):
            tag_def = book.get(tag_id)
            if tag_def is None:
                continue
            effects = tag_def.effects_at("on_expire")
            if not effects:
                continue
            state.journal.add(
                round_no=state.round_no,
                kind=KIND_TURN,
                target=cell_id,
                op="on_expire",
                note=f"地块标签 {tag_def.label or tag_id} 到期",
                tag=tag_id,
            )
            occupants = [
                u for u in state.units.values()
                if u.standing and u.cell == cell_id
            ]
            for unit in occupants or [None]:
                ctx = EffectContext(
                    state=state,
                    target_cell=cell_id,
                    caster=unit,
                    target_unit=unit,
                    skill=None,
                    book=book,
                    rng=rng if rng is not None else random.Random(),
                )
                execute_effects(ctx, effects)
                ran += 1
    return ran
