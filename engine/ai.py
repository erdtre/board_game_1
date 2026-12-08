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
from .auras import units_within
from .checks import death_probability
from .effects import EffectError
from .factions import NEUTRAL_SIDE, PLAYER_SIDE
from .geometry import cell_xy, unit_xy
from .preview import skill_preview
from .skill import Skill, check_target, distance_m
from .summon import SummonError
from .tags import TagBook
from .unit import Unit

__all__ = [
    "PLAYER_SIDE",
    "KILL_CHANCE",
    "DANGER_CHANCE",
    "Shot",
    "AreaShot",
    "damage_profile",
    "is_ai_controlled",
    "enemies_of",
    "nearest_enemy",
    "pick_shot",
    "pick_area",
    "pick_summon",
    "self_care_skill",
    "take_turn",
]

# 斩杀率到这个数就"先收人头"，别再去磨别人（0.8 = 基本确定能杀掉）
KILL_CHANCE = 0.8
# 自己的失能概率到这个数就考虑自保（治疗 / 上盾）
DANGER_CHANCE = 0.25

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
    """期望收益：**伤害 × 斩杀率**（2026-12-08 改）。

    第一版是 `(伤害, 斩杀率)` 的字典序——只看"打得疼"，所以 AI 会对着 5% 斩杀率的
    满血目标一直磨，而放着旁边 60% 的残血不管。改成乘法后，"能收的人头"才值得优先。

    平手时再比斩杀率（`Shot.chance`），保证同分情况下的选择是确定的。
    """
    return (shot.damage * shot.chance, shot.chance)


def damage_profile(skill: Skill) -> tuple[float, float]:
    """(基伤合计, 范围半径)。**会钻进 `area` 的嵌套效果里**。

    之前只看顶层的 `damage_add`，所以「冰爆」这种把伤害包在 `area` 里的技能
    AI 完全看不见。这里递归扫描：顶层有伤害 → 半径 0（单体）；伤害在 area 里
    → 半径取那条 area 的。
    """
    def scan(effects) -> tuple[float, float]:
        total = 0.0
        radius = 0.0
        for eff in effects or []:
            op = eff.get("op")
            if op == "damage_add":
                amount = float(eff.get("amount", 0))
                if amount > 0:
                    total += amount
            elif op == "area":
                sub_total, sub_radius = scan(eff.get("effects"))
                if sub_total > 0:
                    total += sub_total
                    radius = max(radius, float(eff.get("radius", 0)) or sub_radius)
        return total, radius

    return scan(skill.effects)


def _damaging_skills(unit: Unit, skills: dict[str, Skill]) -> list[Skill]:
    """这个单位学过的、**单体**能造成伤害的技能。

    `reach is None`（自疗/溃逃）不参与输出；范围技能走 `pick_area`，
    不在这里混着，否则"拿敌人所在格当落点"会把单体逻辑撑歪。
    """
    out: list[Skill] = []
    for sid in unit.skill_ids:
        skill = skills.get(sid)
        if skill is None or skill.reach is None:
            continue
        base, radius = damage_profile(skill)
        if base > 0 and radius <= 0:
            out.append(skill)
    return out


def _area_skills(unit: Unit, skills: dict[str, Skill]) -> list[Skill]:
    """能造成伤害的**范围**技能。"""
    out: list[Skill] = []
    for sid in unit.skill_ids:
        skill = skills.get(sid)
        if skill is None:
            continue
        base, radius = damage_profile(skill)
        if base > 0 and radius > 0:
            out.append(skill)
    return out


def pick_shot(state, unit: Unit, skills: dict[str, Skill]) -> Shot | None:
    """现在能打出的最高分**单体**出手。打不到任何人就返回 None。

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


@dataclass(frozen=True, slots=True)
class AreaShot:
    """一次范围出手：落点 + 期望收益（敌方收益减去打到友军的代价）。"""

    skill: Skill
    center: str
    score: float
    hits: tuple[str, ...]


def pick_area(state, unit: Unit, skills: dict[str, Skill]) -> AreaShot | None:
    """挑一个范围落点：枚举"敌方所在格"当圆心，算期望收益。

    收益 = Σ(对敌：伤害 × 斩杀率) − Σ(对自己人和自己：同样口径)。
    范围是"全打"，所以必须把误伤算进去，否则 AI 会往自己人堆里放冰爆。

    近似（已知、可接受）：不算标签修正（亡灵怕火之类），只看基伤 × 距离衰减。
    """
    best: AreaShot | None = None
    enemies = [e for e in enemies_of(state, unit) if e.cell is not None]
    if not enemies:
        return None

    for skill in _area_skills(unit, skills):
        base, radius = damage_profile(skill)
        for center_cell in {e.cell for e in enemies}:
            if not check_target(state, unit.id, skill, center_cell):
                continue
            center_xy = cell_xy(state.board, center_cell)
            power = skill.power_scale(
                distance_m(state, unit, center_cell)
            )
            score = 0.0
            hits: list[str] = []
            for target in units_within(state, center_xy, radius):
                damage = base * power
                chance = death_probability(
                    target.total_damage(None) + damage, target.resist.value
                )
                value = damage * chance
                if target.id in {e.id for e in enemies}:
                    score += value
                else:
                    score -= value
                hits.append(target.id)
            if not hits:
                continue
            if best is None or score > best.score:
                best = AreaShot(skill, center_cell, score, tuple(sorted(hits)))
    return best


def pick_summon(state, unit: Unit, skills: dict[str, Skill], book=None) -> Skill | None:
    """现在该不该召唤：只在"不会因此少打一刀"时召唤。

    判定很简单：召唤费付完之后，**还剩得下一次最便宜的进攻**，或者**本来就打不到人**。
    这样亡灵法师不会因为召唤把这一回合的输出全吃掉。
    """
    for sid in unit.skill_ids:
        skill = skills.get(sid)
        if skill is None or not any(e.get("op") == "summon" for e in skill.effects):
            continue
        if not skill.allows("self"):
            continue          # 现在只会在自己脚边召唤
        if not check_target(state, unit.id, skill, unit.cell, book=book):
            continue
        cost = actions.skill_cost(unit, skill, book)
        cheapest_attack = None
        for attack in _damaging_skills(unit, skills) + _area_skills(unit, skills):
            price = actions.skill_cost(unit, attack, book)
            cheapest_attack = price if cheapest_attack is None else min(cheapest_attack, price)

        allies = [
            u for u in state.units.values()
            if u.standing
            and getattr(u, "kind", "combatant") == "combatant"
            and u.side == unit.side
        ]
        outnumbered = len(allies) < len(enemies_of(state, unit))

        # 值得召唤的两种情况：
        # 1) 本来就打不到人（这一回合的 AP 没有更好的去处）；
        # 2) 人数劣势，而且召唤完还剩得下一次进攻（不会白丢一刀）。
        # 不做"召唤物值多少分"的估值——那需要玩法上的判断，留给调参时再定。
        if cheapest_attack is None:
            return skill
        if outnumbered and unit.ap - cost >= cheapest_attack:
            return skill
    return None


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


def self_care_skill(
    state, unit: Unit, skills: dict[str, Skill], book: TagBook | None = None
) -> Skill | None:
    """现在值得给自己用的"保命技能"，没有就 None。

    只认两种、都要求**目标是自己**（`target_kinds` 含 `self`）：
    - **治疗**：效果里有 `damage_remove`，且身上确实有伤可治；
    - **护盾/增益**：效果里有 `tag_add`，且那个标签现在**不在**身上（不然就是白放）。

    这是"AI 会用盾墙/治疗术"的全部规则——不做取舍评分，只回答"有没有更该做的事"。
    """
    total = unit.total_damage(None)
    for sid in unit.skill_ids:
        skill = skills.get(sid)
        if skill is None or not skill.allows("self"):
            continue
        if not check_target(state, unit.id, skill, unit.cell, book=book):
            continue          # 行动力不足 / 目标不合法，直接跳过
        for eff in skill.effects:
            op = eff.get("op")
            if op == "damage_remove" and total > 0:
                return skill
            if op == "tag_add":
                tag_id = eff.get("tag")
                if isinstance(tag_id, str) and not unit.has_tag(tag_id):
                    return skill
    return None


def _cast(
    state,
    unit: Unit,
    skill: Skill,
    target: Unit,
    book: TagBook | None,
    templates: dict | None,
    rng: random.Random | None,
    shot: Shot | None,
    *,
    target_cell: str | None = None,
) -> tuple[list[str], bool]:
    """放一个技能并返回（日志行, 是否成功）。

    成功与否要回报给调用方：预判说能打、真打却失败，说明两套判断不一致，
    应当停下来把原因说出来，而不是换个动作把日志糊过去。
    """
    name = unit.name or unit.id
    label = skill.name or skill.id
    cell = target_cell or target.cell
    if cell is None:
        return [f"{name} 想用「{label}」，但目标不在棋盘上"], False
    if target_cell is not None:
        target_name = f"落点 {cell}"
    else:
        target_name = "自己" if target.id == unit.id else (target.name or target.id)
    try:
        result = actions.use_skill(
            state, unit.id, skill, cell,
            rng=rng, book=book, templates=templates,
        )
    except (EffectError, SummonError) as exc:
        return [f"{name} 用「{label}」失败：{exc}"], False
    if not result:
        return [f"{name} 想用「{label}」打 {target_name}，却失败了：{result.reason}"], False
    if shot is None:
        return [f"{name} 用「{label}」（目标：{target_name}）"], True
    return [
        f"{name} 用「{label}」打 {target_name}："
        f"约 {shot.damage:.1f} 伤害，斩杀率 {shot.chance:.1%}"
    ], True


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
        area = pick_area(state, unit, skills)

        # ① 能确定收人头 → 先收（"斩杀率够高"比"这一下打得疼"更值得）
        if shot is not None and shot.chance >= KILL_CHANCE:
            out, ok = _cast(state, unit, shot.skill, shot.target, book, templates, rng, shot)
            lines.extend(out)
            if not ok:
                break
            continue

        # ② 自己快死了 → 先自保（治疗 / 上盾），这比再磨一刀更值
        if death_probability(unit.total_damage(None), unit.resist.value) >= DANGER_CHANCE:
            care = self_care_skill(state, unit, skills, book)
            if care is not None:
                out, ok = _cast(state, unit, care, unit, book, templates, rng, None)
                lines.extend(out)
                if not ok:
                    break
                continue

        # ③ 召唤：只在"不会因此少打一刀"时才做（pick_summon 里判的）
        summon_skill = pick_summon(state, unit, skills, book)
        if summon_skill is not None:
            out, ok = _cast(state, unit, summon_skill, unit, book, templates, rng, None)
            lines.extend(out)
            if not ok:
                break
            continue

        # ④ 输出：单体出手 vs 范围落点，比期望收益
        shot_value = _score(shot)[0] if shot is not None else float("-inf")
        area_value = area.score if area is not None else float("-inf")
        if area is not None and area_value > 0 and area_value > shot_value:
            out, ok = _cast(
                state, unit, area.skill, unit, book, templates, rng, None,
                target_cell=area.center,
            )
            lines.extend(out)
            if not ok:
                break
            continue
        if shot is not None:
            out, ok = _cast(state, unit, shot.skill, shot.target, book, templates, rng, shot)
            lines.extend(out)
            if not ok:
                break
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
