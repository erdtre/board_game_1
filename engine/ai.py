"""人机单位：每回合挑一个动作，走一次 / 打一次就结束。

为什么这么笨
-----------
HANDOFF §7.1 要的是"先做最笨但能打的一版"：只找最近敌人、走到射程内、
放伤害最高的技能。所以这里**没有**行为树、没有权重表、没有"走位博弈"，
只有一个排序函数。先让它会打人，再让它打得聪明。

刻意的边界（每条都是"现在不做，不是忘了"）
-----------------------------------------
1. 敌我只看 `side`：不同即敌对，`neutral` 不参与（区域全是 neutral）。
   这条规则由用户在 2026-12-08 拍板：red 是玩家，green/blue 互殴。
2. **不算自身暴露风险**：`preview.skill_preview` 只用施法者**当前**坐标，
   算不出"我站到 P 点会挨多少"。要算得先给预览加"假设位置"参数，
   别在这里用临时挪动单位之类的招数硬凑。
3. 一回合最多两个动作（走一次 + 打一次）。多给会让"行动力不够还出手"
   这类 bug 藏起来——HANDOFF §8 ① 的格子假设就是这么爆的。

为什么不自己算伤害
-----------------
`skill_preview` 是唯一预判实现（见 preview.py 的注释）。这里要是自己乘一遍
衰减，迟早出现"玩家看到 19.4、AI 算出 21"的两套规则。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from . import actions
from .factions import NEUTRAL_SIDE, PLAYER_SIDE
from .geometry import unit_xy
from .preview import skill_preview
from .skill import Skill
from .tags import TagBook
from .unit import Unit

__all__ = [
    "PLAYER_SIDE",
    "NEUTRAL_SIDE",
    "Shot",
    "is_ai_controlled",
    "enemies_of",
    "nearest_enemy",
    "take_turn",
]

# 玩家控制的阵营 / 中立方都定义在 `factions` 里（单一事实源）：
# 胜负判定（outcome）和 AI 归属（is_ai_controlled）必须说的是同一个 "red"。


def _kind(unit: Unit) -> str:
    return getattr(unit, "kind", "combatant")


def is_ai_controlled(unit: Unit) -> bool:
    """这个单位该由 AI 行动吗？区域不行动，所以直接排除。"""
    return _kind(unit) == "combatant" and unit.side != PLAYER_SIDE


def enemies_of(state, unit: Unit) -> list[Unit]:
    """和 `unit` 敌对的单位：**side 不同**、不是中立、还站着的战斗员。"""
    out: list[Unit] = []
    for other in state.units.values():
        if other.id == unit.id or not other.standing:
            continue
        if _kind(other) != "combatant":
            continue
        if other.side == NEUTRAL_SIDE or other.side == unit.side:
            continue
        out.append(other)
    return out


def gap_m(state, a: Unit, b: Unit) -> float | None:
    """两个单位之间的直线距离（米）。有一方不在棋盘上就返回 None。"""
    pa, pb = unit_xy(state.board, a), unit_xy(state.board, b)
    if pa is None or pb is None:
        return None
    return math.dist(pa, pb)


def nearest_enemy(state, unit: Unit) -> Unit | None:
    """最近的敌人。AI 第一版只认这一个"目标"。"""
    best: Unit | None = None
    best_gap: float | None = None
    for enemy in enemies_of(state, unit):
        gap = gap_m(state, unit, enemy)
        if gap is None:
            continue
        if best_gap is None or gap < best_gap:
            best, best_gap = enemy, gap
    return best


@dataclass(frozen=True, slots=True)
class Shot:
    """一次"现在就能打出去"的出手。分数在 `_score` 里定。"""

    skill: Skill
    target: Unit
    damage: float
    chance: float


def _score(shot: Shot) -> tuple[float, float]:
    """先看伤害，伤害一样再看斩杀率。故意简单——第一版只要"打得疼"。"""
    return (shot.damage, shot.chance)


def _damaging_skills(unit: Unit, skills: dict[str, Skill]) -> list[Skill]:
    """这个单位学过的、能造成伤害的技能（按基伤降序）。

    `reach is None` 的技能（自疗、溃逃）不参与输出——第一版不教 AI 自保。
    """
    out: list[Skill] = []
    for sid in unit.skill_ids:
        skill = skills.get(sid)
        if skill is None or skill.reach is None:
            continue
        base = sum(
            float(eff.get("amount", 0))
            for eff in skill.effects
            if eff.get("op") == "damage_add" and float(eff.get("amount", 0)) > 0
        )
        if base > 0:
            out.append(skill)
    return out


def pick_shot(state, unit: Unit, skills: dict[str, Skill]) -> Shot | None:
    """现在能打出的最高分出手。打不到任何人就返回 None。

    合法性一律问 `skill_preview`（它内部调 `check_target`），所以行动力不够、
    射程不够、目标种类不对，这里都会自然返回 None，不需要另写一套判断。
    """
    best: Shot | None = None
    for skill in _damaging_skills(unit, skills):
        for enemy in enemies_of(state, unit):
            if enemy.cell is None:
                continue
            preview = skill_preview(state, unit.id, skill, enemy.cell)
            if not preview.ok or preview.damage <= 0 or preview.chance is None:
                continue
            shot = Shot(skill, enemy, preview.damage, preview.chance)
            if best is None or _score(shot) > _score(best):
                best = shot
    return best


def ideal_range(unit: Unit, skills: dict[str, Skill]) -> float | None:
    """最想保持的距离（米）：基伤最高那个技能的"满伤边界"。

    走到这个距离上，伤害最大且不用冒进——这就是第一版全部的"走位"。
    """
    candidates = _damaging_skills(unit, skills)
    if not candidates:
        return None
    best = max(
        candidates,
        key=lambda s: sum(
            float(eff.get("amount", 0))
            for eff in s.effects
            if eff.get("op") == "damage_add"
        ),
    )
    assert best.reach is not None  # _damaging_skills 已过滤
    return max(best.flat * best.reach, actions.MIN_UNIT_GAP + 0.05)


def step_toward(
    state,
    unit: Unit,
    target: Unit,
    standoff: float,
    book: TagBook | None = None,
) -> str | None:
    """朝目标走到 `standoff` 米外（行动力不够就走多少算多少）。

    返回 None 表示走成了；返回字符串是**能直接打印给人看**的失败原因。
    失败要显式说出来（协议 §5.3），不能静默跳过——否则界面上表现为
    "AI 站着不动"，没人知道是被谁挡住了。
    """
    here = unit_xy(state.board, unit)
    there = unit_xy(state.board, target)
    if here is None or there is None:
        return "有一方不在棋盘上"
    gap = math.dist(here, there)
    if gap <= standoff + 1e-9:
        return None  # 已经在理想距离内，不用走

    per_meter = actions.move_cost(unit, book)
    if per_meter <= 0:
        return "每米行动力为 0（数据错误）"
    can_walk = unit.ap / per_meter
    walk = min(gap - standoff, can_walk)
    if walk < 0.05:
        return f"行动力不够靠近（{unit.ap:.1f} 点，最多走 {can_walk:.2f} 米）"

    # 走 walk 米 = 沿连线推进 walk/gap 的比例；剩下的 gap-walk 正好是 standoff
    ratio = walk / gap
    x = here[0] + (there[0] - here[0]) * ratio
    y = here[1] + (there[1] - here[1]) * ratio
    result = actions.move_to(state, unit.id, x, y, book=book)
    if not result:
        return result.reason
    return None


def take_turn(
    state,
    unit: Unit,
    skills: dict[str, Skill],
    book: TagBook | None = None,
    *,
    templates: dict | None = None,
    rng: random.Random | None = None,
    max_actions: int = 2,
) -> list[str]:
    """让 `unit` 行动完这一回合，返回要打印给人的日志行。

    只动这一个单位：**不推进回合**。调用方（play.py / view.py）负责
    `end_turn` / `begin_turn` —— 引擎里不偷偷改回合指针，否则撤销和
    日志都会对不上。
    """
    if not is_ai_controlled(unit):
        raise ValueError(
            f"{unit.id}（side={unit.side}）归玩家控制，不该交给 AI 行动"
        )

    name = unit.name or unit.id
    lines: list[str] = []
    for _ in range(max_actions):
        if not unit.standing:
            break

        shot = pick_shot(state, unit, skills)
        if shot is not None:
            target_name = shot.target.name or shot.target.id
            assert shot.target.cell is not None  # pick_shot 已过滤
            result = actions.use_skill(
                state, unit.id, shot.skill, shot.target.cell,
                rng=rng, book=book, templates=templates,
            )
            if not result:
                # 预判说能打、真打失败 = 两套判断不一致，要说出来而不是换个动作
                lines.append(
                    f"{name} 想用「{shot.skill.name or shot.skill.id}」打 {target_name}，"
                    f"却失败了：{result.reason}"
                )
                break
            lines.append(
                f"{name} 用「{shot.skill.name or shot.skill.id}」打 {target_name}："
                f"约 {shot.damage:.1f} 伤害，斩杀率 {shot.chance:.1%}"
            )
            continue

        enemy = nearest_enemy(state, unit)
        if enemy is None:
            lines.append(f"{name} 没看到敌人，原地待命")
            break
        standoff = ideal_range(unit, skills)
        if standoff is None:
            lines.append(f"{name} 没有能造成伤害的技能，原地待命")
            break
        gap = gap_m(state, unit, enemy)
        if gap is not None and gap <= standoff:
            # 走到理想距离了却还是打不出去：射程还有"格"这道闸门（D8 双闸门），
            # 或者行动力已经不够。这种情况要直说，别让 AI 一边报告"在走"一边原地不动。
            lines.append(
                f"{name} 已经贴到 {enemy.name or enemy.id} 身边 {gap:.1f} 米，"
                "仍然打不出去（射程按「格」算，或行动力不够）"
            )
            break
        why = step_toward(state, unit, enemy, standoff, book)
        if why is not None:
            lines.append(f"{name} 想靠近 {enemy.name or enemy.id}：{why}")
            break
        lines.append(f"{name} 朝 {enemy.name or enemy.id} 移动，剩 {unit.ap:.1f} 行动力")

    if not lines:
        lines.append(f"{name} 没有可做的动作")
    return lines
