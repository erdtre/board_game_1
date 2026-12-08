"""技能：数据模型、加载、目标合法性校验。

这一层**只回答"能不能打"**，不产生任何效果、不扣行动力、不改状态。
真正的执行在 effects.py（P4-b）。分开的理由：校验错误和执行错误是两类 bug，
混在一起时"技能没打到人"到底是选错了还是算错了，很难分清。

目标用**格 id** 表达，不用角色 id
--------------------------------
一个技能可以打自身、别的角色、空地，三者都能落到"某一格"上：
- 目标格 == 施法者所在格  → 种类 "self"
- 目标格上有别的角色      → 种类 "other"
- 目标格是空的            → 种类 "empty"

这样校验、前端高亮、以及地块标签（打在格上）三者用的是同一个坐标，
不必为"打人"和"打地"写两套寻址。要打某个角色时，先取它的 `unit.cell`。

校验顺序是有意的
----------------
活不活 → 行动力 → 格存不存在 → **目标种类对不对** → 够不够得着 → 空地相邻。

种类排在距离之前：种类不符是"这技能根本不干这事"，距离不够是"干这事但够不着"。
前者是定性错误，后者是定量错误，**定性先报**。否则给"包扎"点一个敌人，
提示"超出射程"会让人以为靠近点就行了，结果靠近了照样不行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import math

from .geometry import PIXELS_PER_METER, cell_xy, distance, unit_xy  # noqa: F401
from .state import GameState
from .tags import TagBook, action_cost_add_of
from .unit import Unit

__all__ = [
    "TARGET_KINDS",
    "SkillError",
    "Skill",
    "TargetCheck",
    "target_kind",
    "check_target",
    "valid_targets",
    "load_skill",
    "load_skills",
]

TARGET_KINDS = ("self", "other", "empty")

# OQ-08 的结论：空地目标必须与施法者相邻，不论技能射程多远。
# 想改成"按射程打空地"，把这里置 False 即可，其余逻辑不用动。
EMPTY_TARGET_REQUIRES_ADJACENT = True


class SkillError(ValueError):
    """技能数据非法。"""


@dataclass(slots=True)
class Skill:
    id: str
    name: str = ""
    tag_ids: list[str] = field(default_factory=list)
    ap_cost: int = 0
    target_kinds: list[str] = field(default_factory=lambda: ["other"])
    range: int = 1
    # 有效射程（米）。None = 不做距离衰减（自疗、溃逃这类）。
    reach: float | None = None
    # reach 的多少比例内不掉伤害；之后线性衰减到 reach 处归零。
    flat: float = 0.0
    # 衰减形状：linear 直线 / soft 先慢后快（弓）/ sharp 先快后慢（剑尖）
    curve: str = "linear"
    effects: list[dict[str, Any]] = field(default_factory=list)
    desc: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise SkillError("技能缺少 id")
        if self.ap_cost < 0:
            raise SkillError(f"技能 {self.id!r} 的行动力消耗不能为负: {self.ap_cost}")
        if self.range < 0:
            raise SkillError(f"技能 {self.id!r} 的射程不能为负: {self.range}")
        if self.reach is not None and self.reach <= 0:
            raise SkillError(f"技能 {self.id!r} 的 reach 必须大于 0（不想衰减就别写这个字段）")
        if self.curve not in ("linear", "soft", "sharp"):
            raise SkillError(
                f"技能 {self.id!r} 的 curve 只能是 linear/soft/sharp，收到 {self.curve!r}"
            )
        if not (0.0 <= self.flat < 1.0):
            raise SkillError(f"技能 {self.id!r} 的 flat 必须在 [0,1) 之间: {self.flat}")
        if not self.target_kinds:
            raise SkillError(f"技能 {self.id!r} 至少要允许一种目标类型")
        for kind in self.target_kinds:
            if kind not in TARGET_KINDS:
                raise SkillError(
                    f"技能 {self.id!r} 的目标类型 {kind!r} 非法，只支持 {TARGET_KINDS}"
                )
        if len(set(self.target_kinds)) != len(self.target_kinds):
            raise SkillError(f"技能 {self.id!r} 的目标类型有重复")
        for i, eff in enumerate(self.effects):
            if not isinstance(eff, dict) or not isinstance(eff.get("op"), str):
                raise SkillError(
                    f"技能 {self.id!r} 的第 {i} 个效果不是合法字典（必须含字符串 op）: {eff!r}"
                )

    def power_scale(self, dist_m: float) -> float:
        """按距离给出威力系数（0~1）。

        `flat` 比例内不掉；之后线性衰减，到 `reach` 处归零。
        `reach` 为 None 时永远返回 1（不做距离衰减）。
        """
        if self.reach is None:
            return 1.0
        if dist_m <= self.flat * self.reach:
            return 1.0
        if dist_m >= self.reach:
            return 0.0
        flat_edge = self.flat * self.reach
        span = self.reach - flat_edge
        if span <= 0:
            return 0.0
        u = (dist_m - flat_edge) / span          # 衰减区进度 0→1
        if self.curve == "soft":
            return 1.0 - u * u                   # 先慢后快：弓
        if self.curve == "sharp":
            return (1.0 - u) * (1.0 - u)         # 先快后慢：剑尖/枪尖
        return 1.0 - u                           # 线性

    def allows(self, kind: str) -> bool:
        return kind in self.target_kinds

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "tag_ids": list(self.tag_ids),
            "ap_cost": self.ap_cost,
            "target_kinds": list(self.target_kinds),
            "range": self.range,
            "reach": self.reach,
            "flat": self.flat,
            "curve": self.curve,
            "effects": [dict(e) for e in self.effects],
            "desc": self.desc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Skill:
        return cls(
            id=data["id"],
            name=data.get("name", ""),
            tag_ids=list(data.get("tag_ids", [])),
            ap_cost=int(data.get("ap_cost", 0)),
            target_kinds=list(data.get("target_kinds", ["other"])),
            range=int(data.get("range", 1)),
            reach=None if data.get("reach") is None else float(data["reach"]),
            flat=float(data.get("flat", 0.0)),
            curve=str(data.get("curve", "linear")),
            effects=list(data.get("effects", [])),
            desc=data.get("desc", ""),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> Skill:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"技能文件不存在: {p}")
        with p.open("r", encoding="utf-8-sig") as f:
            return cls.from_dict(json.load(f))


@dataclass(frozen=True, slots=True)
class TargetCheck:
    """校验结果。`ok` 为假时 `reason` 是可以直接显示给玩家的中文原因。"""

    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _fail(reason: str) -> TargetCheck:
    return TargetCheck(False, reason)


_OK = TargetCheck(True)


def distance_m(state: GameState, caster: Unit, cell_id: str) -> float:
    """施法者到某一格（或站在格上的单位）的直线距离（米）。

    用连续坐标，所以"站在这格中间"和"站在这格边缘"会有不同结果。
    """
    a = unit_xy(state.board, caster)
    if a is None:
        return 0.0
    occupant = state.unit_at(cell_id)
    b = unit_xy(state.board, occupant) if occupant is not None else cell_xy(state.board, cell_id)
    if b is None:
        return 0.0
    return math.dist(a, b)


def _is_area(skill: Skill) -> bool:
    """这个技能是不是"范围落点"型（效果里含 `area` op）。

    只做字符串检查，不 import effects（会成环）；`area` 这个名字是
    effects.py 与数据之间的约定，和 check_content 的 OP_SCHEMA 一致。
    """
    return any(
        isinstance(eff, dict) and eff.get("op") == "area" for eff in skill.effects
    )


def target_kind(state: GameState, caster: Unit, cell_id: str) -> str:
    """把"某一格"翻译成目标种类。"""
    if caster.cell == cell_id:
        return "self"
    if state.unit_at(cell_id) is not None:
        return "other"
    return "empty"


def _check(
    state: GameState,
    caster: Unit,
    skill: Skill,
    cell_id: str,
    dist: int | None,
    *,
    book: TagBook | None = None,
) -> TargetCheck:
    """核心校验。`dist` 由调用方算好传进来，避免每个目标都跑一遍 BFS。

    `book` 给了才算标签加价（「寒冷」会让技能多花 1 点行动力），
    这样校验用的价格和 `actions.use_skill` 扣的价格是同一个数。
    """
    if not caster.standing:
        return _fail(f"{caster.name or caster.id} 已失去战斗能力，无法行动")
    if caster.cell is None:
        return _fail(f"{caster.name or caster.id} 不在棋盘上")
    need = skill.ap_cost + action_cost_add_of(caster, book)
    if caster.ap < need:
        return _fail(
            f"行动力不足：{skill.name or skill.id} 需要 {need}，现有 {int(caster.ap)}"
        )
    if cell_id not in state.board:
        return _fail(f"目标格 {cell_id!r} 不存在")

    kind = target_kind(state, caster, cell_id)
    if not skill.allows(kind):
        labels = {"self": "自身", "other": "其他角色", "empty": "空地"}
        allowed = "、".join(labels.get(k, k) for k in skill.target_kinds)
        return _fail(f"目标类型不符：这个技能只能作用于 {allowed}")

    # 闸门一：拓扑距离（几格以内）—— 决定"选不选得中"
    if dist is None:
        return _fail("目标不可达（中间没有相邻通路）")
    if dist > skill.range:
        return _fail(f"超出射程：距离 {dist} 格，射程 {skill.range} 格")

    # 闸门二：直线距离（米）—— 决定"够不够得着"，同时按距离衰减伤害
    if skill.reach is not None:
        gap = distance_m(state, caster, cell_id)
        if gap > skill.reach:
            return _fail(f"超出射程：{gap:.1f} 米 > {skill.reach:g} 米")

    if kind == "empty" and EMPTY_TARGET_REQUIRES_ADJACENT and dist != 1:
        # 范围技能例外：落点可以是任意一点（否则"往空地放范围"永远只能贴脸打）
        if not _is_area(skill):
            return _fail("空地目标必须与施法者相邻")

    return _OK


def check_target(
    state: GameState,
    caster_id: str,
    skill: Skill,
    target_cell: str,
    *,
    book: TagBook | None = None,
) -> TargetCheck:
    """能不能对 `target_cell` 用这个技能。"""
    try:
        caster = state.unit(caster_id)
    except KeyError:
        return _fail(f"施法者 {caster_id!r} 不存在")

    if target_cell not in state.board:
        return _fail(f"目标格 {target_cell!r} 不存在")

    dist = None if caster.cell is None else state.board.distance(caster.cell, target_cell)
    return _check(state, caster, skill, target_cell, dist, book=book)


def valid_targets(
    state: GameState, caster_id: str, skill: Skill, *, book: TagBook | None = None
) -> list[str]:
    """所有合法目标格。前端拿它画高亮，比逐个格子问一遍省事。

    只跑一次 BFS：射程之外的格直接不参与判定。
    """
    try:
        caster = state.unit(caster_id)
    except KeyError:
        return []
    if not caster.standing or caster.cell is None:
        return []
    _ = EMPTY_TARGET_REQUIRES_ADJACENT  # 语义保留：空地仍要求相邻时由 _check 判

    # 只在"射程内"的格里挑；空地的相邻限制更严，由 _check 再筛。
    span = max(skill.range, 1 if EMPTY_TARGET_REQUIRES_ADJACENT else skill.range)
    reachable = state.board.cells_within(caster.cell, span)

    out: list[str] = []
    for cell_id, dist in reachable.items():
        if _check(state, caster, skill, cell_id, dist, book=book):
            out.append(cell_id)
    return out


# --------------------------------------------------------------------------- #
# 载入
# --------------------------------------------------------------------------- #


def load_skill(path: str | Path) -> Skill:
    return Skill.from_json(path)


def load_skills(directory: str | Path) -> dict[str, Skill]:
    """把目录下所有 *.json 读成 {技能id: 技能}。"""
    d = Path(directory)
    if not d.is_dir():
        raise NotADirectoryError(f"不是目录: {d}")
    out: dict[str, Skill] = {}
    for p in sorted(d.glob("*.json")):
        skill = Skill.from_json(p)
        if skill.id in out:
            raise SkillError(f"技能 id 重复: {skill.id!r}（文件 {p.name}）")
        out[skill.id] = skill
    return out
