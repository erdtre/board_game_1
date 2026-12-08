"""标签定义：一个标签"是什么、什么时候发作"。

和 `TagRef` 的关系
------------------
- `TagRef`（在 unit.py）是**实例**：挂在某个角色或某格上，记层数、剩余回合。
- `TagDef`（这里）是**定义**：从 `data/tags/*.json` 读，记显示名、钩子、默认时限。

同一个 id 两边都要有。定义缺失时不会崩，但会在日志里留一条明确的警告——
因为游戏跑起来之后才发现少一个 json，比加载时就报错更难查。

钩子目前四种
------------
- `turn_start`：角色自己的回合开始（持续伤害在这里掉血）
- `turn_end`：角色自己的回合结束（结算后倒计时 -1）
- `on_incoming_skill`：被技能命中时修正技能参数（P5-b 才接）
- `on_expire`：**标签到期**的那一刻（`turn.end_turn` 倒计时归零后触发，
  按 1 次结算，不乘层数）。注意它和 `tag_remove` 不同：被主动移除不算到期，
  所以不会触发——"到期"是时间到了，"移除"是有人把它拿掉了。

钩子内容是一串普通 op，和技能的 `effects` 是同一种东西，所以执行器只有一套。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

__all__ = [
    "ACTION_COST_ADD_CAP",
    "HOOK_TIMINGS",
    "TagError",
    "TagDef",
    "TagBook",
    "action_cost_add_of",
    "load_tag",
    "load_tags",
]

HOOK_TIMINGS = ("turn_start", "turn_end", "on_incoming_skill", "on_outgoing_skill", "on_expire")

# 标签能把"一次行动"加价到最多多少点（技能和移动共用这个上限）。
# 不封顶的话，「寒冷」叠几层就能让 5AP 的单位一回合什么都做不了。
ACTION_COST_ADD_CAP = 2


class TagError(ValueError):
    """标签定义非法。"""


@dataclass(slots=True)
class TagDef:
    id: str
    label: str = ""
    stackable: bool = False
    hooks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    duration_default: int | None = None
    scale_by_stacks: bool = False
    priority: int = 10
    # 带这个标签的角色，每走一格要多花几点行动力（1 = 减速）
    move_cost_add: int = 0
    # 带这个标签的角色，**做任何事**（移动 / 施法）都要多花几点行动力。
    # 和 move_cost_add 的区别：那个只管移动，这个连技能一起加价（例：「寒冷」）。
    action_cost_add: int = 0
    # 挂着就一直生效的被动数值加成：{"resist": 15, "initiative": 2}。
    # 挂上/移除标签时自动增删对应的 Stat 修正器（id 约定 `tag:<标签id>:<字段>`），
    # 到期移除也走同一条路，所以不会出现"标签没了但加成还在"。
    passive_add: dict[str, float] = field(default_factory=dict)
    # 被技能命中时的"反应"：满足条件就执行一串效果（不是改参数，而是办事）。
    # 例：草地「易燃物」被火焰打中 → 给这一格加「燃烧地表」。
    reactions: list[dict[str, Any]] = field(default_factory=list)
    # 这个标签能挂在什么上："unit"（角色）/ "cell"（地块）/ "both"。
    # 编辑器只列 cell/both 的标签，免得把"亡灵"挂到地块上。
    scope: str = "unit"

    def __post_init__(self) -> None:
        if not self.id:
            raise TagError("标签缺少 id")
        for timing, effects in self.hooks.items():
            if timing not in HOOK_TIMINGS:
                raise TagError(
                    f"标签 {self.id!r} 的钩子时机 {timing!r} 非法，只支持 {HOOK_TIMINGS}"
                )
            if not isinstance(effects, list):
                raise TagError(f"标签 {self.id!r} 的 {timing} 钩子必须是列表")
            for i, eff in enumerate(effects):
                if not isinstance(eff, dict) or not isinstance(eff.get("op"), str):
                    raise TagError(
                        f"标签 {self.id!r} 的 {timing} 第 {i} 个效果不是合法字典: {eff!r}"
                    )
        for stat_name in self.passive_add:
            if stat_name not in ("resist", "initiative", "ap_max"):
                raise TagError(
                    f"标签 {self.id!r} 的 passive_add 不支持 {stat_name!r}"
                    "（只支持 resist / initiative / ap_max；行动力请用 ap_add）"
                )
        if self.duration_default is not None and self.duration_default < 0:
            raise TagError(f"标签 {self.id!r} 的默认时限不能为负")
        for i, reaction in enumerate(self.reactions):
            if not isinstance(reaction, dict):
                raise TagError(f"标签 {self.id!r} 的第 {i} 条反应不是字典")
            effects = reaction.get("effects")
            if not isinstance(effects, list) or not effects:
                raise TagError(f"标签 {self.id!r} 的第 {i} 条反应缺少 effects 列表")
            for j, eff in enumerate(effects):
                if not isinstance(eff, dict) or not isinstance(eff.get("op"), str):
                    raise TagError(
                        f"标签 {self.id!r} 第 {i} 条反应的第 {j} 个效果不是合法字典"
                    )

    def effects_at(self, timing: str) -> list[dict[str, Any]]:
        return self.hooks.get(timing, [])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "stackable": self.stackable,
            "hooks": {k: [dict(e) for e in v] for k, v in self.hooks.items()},
            "duration_default": self.duration_default,
            "scale_by_stacks": self.scale_by_stacks,
            "priority": self.priority,
            "move_cost_add": self.move_cost_add,
            "action_cost_add": self.action_cost_add,
            "passive_add": dict(self.passive_add),
            "reactions": [
                {"when": dict(r.get("when") or {}), "effects": [dict(e) for e in r["effects"]]}
                for r in self.reactions
            ],
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TagDef:
        return cls(
            id=data["id"],
            label=data.get("label", ""),
            stackable=bool(data.get("stackable", False)),
            hooks={
                k: [dict(e) for e in v] for k, v in data.get("hooks", {}).items()
            },
            duration_default=data.get("duration_default"),
            scale_by_stacks=bool(data.get("scale_by_stacks", False)),
            priority=int(data.get("priority", 10)),
            move_cost_add=int(data.get("move_cost_add", 0)),
            action_cost_add=int(data.get("action_cost_add", 0)),
            passive_add={k: float(v) for k, v in (data.get("passive_add") or {}).items()},
            reactions=[
                {"when": dict(r.get("when") or {}), "effects": [dict(e) for e in r.get("effects", [])]}
                for r in data.get("reactions", [])
            ],
            scope=data.get("scope", "unit"),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> TagDef:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"标签文件不存在: {p}")
        with p.open("r", encoding="utf-8-sig") as f:
            return cls.from_dict(json.load(f))


class TagBook:
    """标签定义表。可以当字典用。"""

    __slots__ = ("defs",)

    def __init__(self, defs: dict[str, TagDef] | None = None) -> None:
        self.defs: dict[str, TagDef] = dict(defs or {})

    def __len__(self) -> int:
        return len(self.defs)

    def __contains__(self, tag_id: object) -> bool:
        return tag_id in self.defs

    def __iter__(self) -> Iterator[TagDef]:
        return iter(self.defs.values())

    def get(self, tag_id: str) -> TagDef | None:
        return self.defs.get(tag_id)

    def require(self, tag_id: str) -> TagDef:
        try:
            return self.defs[tag_id]
        except KeyError:
            raise KeyError(f"标签定义缺失: {tag_id!r}（已加载的: {sorted(self.defs)}）") from None

    def ids(self) -> list[str]:
        return sorted(self.defs)

    def add(self, tag: TagDef) -> None:
        if tag.id in self.defs:
            raise TagError(f"标签 id 重复: {tag.id!r}")
        self.defs[tag.id] = tag


def load_tag(path: str | Path) -> TagDef:
    return TagDef.from_json(path)


def action_cost_add_of(unit: Any, book: TagBook | None = None) -> int:
    """这个角色每次**行动**要多花几点行动力（技能和移动都算）。

    来源是角色身上标签的 `action_cost_add`（例：「寒冷」）。`stacks` 计入，
    加总封顶 `ACTION_COST_ADD_CAP`。没有标签表就返回 0。
    """
    if book is None:
        return 0
    extra = 0
    for ref in unit.tags.values():
        tag_def = book.get(ref.id)
        if tag_def is not None:
            extra += tag_def.action_cost_add * max(1, ref.stacks)
    return max(0, min(extra, ACTION_COST_ADD_CAP))


def load_tags(directory: str | Path) -> TagBook:
    """把一个目录下的 *.json 读成 TagBook。"""
    d = Path(directory)
    if not d.is_dir():
        raise NotADirectoryError(f"不是目录: {d}")
    book = TagBook()
    for p in sorted(d.glob("*.json")):
        book.add(TagDef.from_json(p))
    return book
