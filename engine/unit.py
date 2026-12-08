"""角色：可修正数值（Stat）、标签引用（TagRef）、模板与实例。

设计依据 docs/03-domain-model.md §3、docs/04-mechanics.md §2。

三个概念要分清
--------------
Stat      可加减的量。基础值(base) + 若干修正器(modifier)。
          - **base 是"稳态值"**：伤害积累、抗性、先攻的永久变化写这里。
          - **modifier 是"临时修正"**：buff/debuff 写这里，带到期回合。
          - 每次命中都往 modifier 里塞一条会让列表无限增长，所以累积型变化必须走 base。
TagRef    角色身上的一个标签实例。只记 id、参数、剩余回合、层数。
          标签的**定义**（有什么钩子）不在这里，在 data/tags/。
Unit      模板的实例，持有"当前"数值。模板 → 实例是复制，不是引用。

关于修正器顺序
--------------
加法和乘法都可交换，所以这里**不存在顺序不确定的问题**。
只有 `set` 类修正器有先后，按 priority 升序、后到者覆盖。
（技能参数上的修正器是另一回事，那个顺序由 effects 层负责，见 04-mechanics §5。）
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "Modifier",
    "Stat",
    "TagRef",
    "UnitTemplate",
    "Unit",
    "merge_tag",
    "load_template",
    "load_templates",
]


def _num(value: float) -> int | float:
    """整数值就用 int 表示，便于 JSON 里出现 20 而不是 20.0。"""
    return int(value) if float(value).is_integer() else value


# --------------------------------------------------------------------------- #
# 数值
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class Modifier:
    """一条修正器。`duration` 为 None 表示永久。"""

    id: str
    kind: str  # "add" | "mul" | "set"
    value: float
    source: str = ""
    duration: int | None = None
    priority: int = 10

    def tick(self) -> bool:
        """回合推进一格。返回 True 表示已到期。"""
        if self.duration is None:
            return False
        self.duration -= 1
        return self.duration <= 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "value": _num(self.value),
            "source": self.source,
            "duration": self.duration,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Modifier:
        kind = data.get("kind", "add")
        if kind not in ("add", "mul", "set"):
            raise ValueError(f"未知的修正器类型 {kind!r}，只支持 add/mul/set")
        return cls(
            id=data["id"],
            kind=kind,
            value=float(data.get("value", 0)),
            source=data.get("source", ""),
            duration=data.get("duration"),
            priority=int(data.get("priority", 10)),
        )


@dataclass(slots=True)
class Stat:
    """基础值 + 修正器。"""

    base: float = 0.0
    minimum: float | None = None
    maximum: float | None = None
    modifiers: list[Modifier] = field(default_factory=list)

    # ---- 读 ----

    @property
    def value(self) -> float:
        v = float(self.base)
        v += sum(m.value for m in self.modifiers if m.kind == "add")
        mul = 1.0
        for m in self.modifiers:
            if m.kind == "mul":
                mul *= m.value
        v *= mul
        sets = [m for m in self.modifiers if m.kind == "set"]
        if sets:
            v = sorted(sets, key=lambda m: m.priority)[-1].value
        if self.minimum is not None:
            v = max(v, self.minimum)
        if self.maximum is not None:
            v = min(v, self.maximum)
        return v

    @property
    def as_int(self) -> int:
        """显示用：四舍五入取整。"""
        return int(round(self.value))

    # ---- 写 ----

    def bump(self, delta: float) -> None:
        """改基础值（累积型变化走这里），并立刻截断到范围内。

        为什么连 base 也截断：若 base 可以飘到范围外，一次 -10 可能看不出变化，
        玩家会以为技能没生效。
        """
        self.base = float(self.base) + float(delta)
        if self.minimum is not None:
            self.base = max(self.base, self.minimum)
        if self.maximum is not None:
            self.base = min(self.base, self.maximum)

    def set_base(self, value: float) -> None:
        self.base = float(value)
        if self.minimum is not None:
            self.base = max(self.base, self.minimum)
        if self.maximum is not None:
            self.base = min(self.base, self.maximum)

    def add_modifier(self, mod: Modifier) -> None:
        """同 id 覆盖旧的那条，避免同一个 buff 叠加出两条。"""
        self.modifiers = [m for m in self.modifiers if m.id != mod.id]
        self.modifiers.append(mod)

    def remove_modifier(self, mod_id: str) -> bool:
        before = len(self.modifiers)
        self.modifiers = [m for m in self.modifiers if m.id != mod_id]
        return len(self.modifiers) != before

    def tick(self) -> list[str]:
        """回合推进，移除到期修正器，返回被移除的 id 列表。"""
        expired: list[str] = []
        kept: list[Modifier] = []
        for m in self.modifiers:
            if m.tick():
                expired.append(m.id)
            else:
                kept.append(m)
        self.modifiers = kept
        return expired

    # ---- 序列化 ----

    def to_dict(self) -> dict[str, Any]:
        return {
            "base": _num(self.base),
            "minimum": None if self.minimum is None else _num(self.minimum),
            "maximum": None if self.maximum is None else _num(self.maximum),
            "modifiers": [m.to_dict() for m in self.modifiers],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Stat:
        return cls(
            base=float(data.get("base", 0)),
            minimum=data.get("minimum"),
            maximum=data.get("maximum"),
            modifiers=[Modifier.from_dict(m) for m in data.get("modifiers", [])],
        )


# --------------------------------------------------------------------------- #
# 标签实例
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class TagRef:
    """角色/地块身上的一个标签。定义在 data/tags/，这里只有实例。"""

    id: str
    params: dict[str, Any] = field(default_factory=dict)
    duration: int | None = None
    stacks: int = 1

    def tick(self) -> bool:
        if self.duration is None:
            return False
        self.duration -= 1
        return self.duration <= 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "params": dict(self.params),
            "duration": self.duration,
            "stacks": self.stacks,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TagRef:
        return cls(
            id=data["id"],
            params=dict(data.get("params", {})),
            duration=data.get("duration"),
            stacks=int(data.get("stacks", 1)),
        )


def merge_tag(existing: TagRef, new: TagRef) -> TagRef:
    """同一 id 的标签再次挂上时怎么合并。

    - 层数相加；
    - 参数取并集，**已有值优先**（先挂上来的参数不被后来的覆盖）；
    - 时限取长者；只要有一方是永久（None），结果就是永久。

    角色和地块共用这套合并规则，所以抽出来放在模块级。
    """
    existing.stacks += new.stacks
    for k, v in new.params.items():
        existing.params.setdefault(k, v)
    if existing.duration is None or new.duration is None:
        existing.duration = None
    else:
        existing.duration = max(existing.duration, new.duration)
    return existing


# --------------------------------------------------------------------------- #
# 光环
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class Aura:
    """光环：拥有者**回合开始时**，对半径 `radius` 内的单位执行 `effects`。

    为什么把它做成所有单位都能有的能力
    --------------------------------
    地块单位不再是一套特殊机制，而就是"一个带光环的单位"：
    角色的"光环技能"和地块的"地块效果"走同一条路（`auras.refresh_auras`）。
    地块和角色的区别只剩下 `kind`（占不占位、能不能被打、挡不挡路）。
    """

    radius: float = 0.0
    effects: list[dict[str, Any]] = field(default_factory=list)
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "radius": _num(self.radius),
            "effects": [dict(e) for e in self.effects],
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Aura":
        return cls(
            radius=float(data.get("radius", 0)),
            effects=[dict(e) for e in data.get("effects", [])],
            label=str(data.get("label", "")),
        )


def parse_auras(data: dict[str, Any]) -> list[Aura]:
    """读 `auras`；同时兼容旧写法 `zone_radius` + `zone_effects`（合成一条光环）。"""
    if "auras" in data:
        return [Aura.from_dict(a) for a in data.get("auras") or []]
    legacy_effects = list(data.get("zone_effects") or [])
    if not legacy_effects:
        return []
    return [Aura(radius=float(data.get("zone_radius", 0)), effects=legacy_effects)]


# --------------------------------------------------------------------------- #
# 模板
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class UnitTemplate:
    """角色的原型。只存"初始长什么样"，不含任何运行时状态。"""

    id: str
    name: str = ""
    image: str = ""
    initiative: float = 0.0
    resist: float = 0.0
    # 位移抗性（0–100）：被推/拉时缩短距离，100 = 纹丝不动（地块用）
    displace_resist: float = 0.0
    ap_max: float = 3.0
    damage: dict[str, float] = field(default_factory=dict)
    tag_ids: list[str] = field(default_factory=list)
    skill_ids: list[str] = field(default_factory=list)
    # "combatant"（战斗员）或 "zone"（地块：不占位、不能被攻击、不挡路）。
    # 行动逻辑两者一样——地块也是"有回合、带光环的单位"，只是没有可做的选择。
    kind: str = "combatant"
    auras: list[Aura] = field(default_factory=list)
    # 死亡时触发的效果链（和标签钩子同一套 op）：召唤继任地块、复活、留下痕迹。
    on_death: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "image": self.image,
            "initiative": _num(self.initiative),
            "resist": _num(self.resist),
            "displace_resist": _num(self.displace_resist),
            "ap_max": _num(self.ap_max),
            "damage": {k: _num(v) for k, v in self.damage.items()},
            "tag_ids": list(self.tag_ids),
            "skill_ids": list(self.skill_ids),
            "kind": self.kind,
            "auras": [a.to_dict() for a in self.auras],
            "on_death": [dict(e) for e in self.on_death],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UnitTemplate:
        if "id" not in data:
            raise ValueError("角色模板缺少 id")
        return cls(
            id=data["id"],
            name=data.get("name", ""),
            image=data.get("image", ""),
            initiative=float(data.get("initiative", 0)),
            resist=float(data.get("resist", 0)),
            displace_resist=float(data.get("displace_resist", 0)),
            ap_max=float(data.get("ap_max", 3)),
            damage={k: float(v) for k, v in data.get("damage", {}).items()},
            tag_ids=list(data.get("tag_ids", [])),
            skill_ids=list(data.get("skill_ids", [])),
            kind=str(data.get("kind", "combatant")),
            auras=parse_auras(data),
            on_death=[dict(e) for e in data.get("on_death", [])],
        )

    @classmethod
    def from_json(cls, path: str | Path) -> UnitTemplate:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"角色模板文件不存在: {p}")
        with p.open("r", encoding="utf-8-sig") as f:
            return cls.from_dict(json.load(f))


# --------------------------------------------------------------------------- #
# 实例
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class Unit:
    """棋盘上的一个角色。"""
    id: str
    template_id: str = ""
    name: str = ""
    side: str = "neutral"
    cell: str | None = None
    # 连续位置（米）。None = 还没定位；场景加载时会用所在格的中心补齐。
    pos: tuple[float, float] | None = None
    standing: bool = True
    image: str = ""
    ap: float = 0.0
    ap_max: Stat = field(default_factory=lambda: Stat(3.0, minimum=0.0))
    resist: Stat = field(default_factory=lambda: Stat(0.0, minimum=0.0))
    # 位移抗性（0–100）：被推/拉时缩短距离，100 = 纹丝不动
    displace_resist: Stat = field(default_factory=lambda: Stat(0.0, minimum=0.0))
    initiative: Stat = field(default_factory=Stat)
    damage: dict[str, Stat] = field(default_factory=dict)
    # 最后一次**实际掉血**的伤害类型。`on_death` 用它判断"死于什么"，
    # 例如"积雪被火烧化→泥"和"被砍碎→消失"要分开写。
    last_damage_type: str = ""
    tags: dict[str, TagRef] = field(default_factory=dict)
    skill_ids: list[str] = field(default_factory=list)
    # "combatant"（战斗员）或 "zone"（地块）：只决定物理语义——
    # 占不占位、能不能被当目标、挡不挡路。行动/光环逻辑两者完全一样。
    kind: str = "combatant"
    # 光环：拥有者回合开始时对半径内生效。地块的"地块效果"就是它的光环。
    auras: list[Aura] = field(default_factory=list)
    # 死亡时触发的效果链（和标签钩子同一套 op）：召唤继任地块、复活、留下痕迹。
    on_death: list[dict[str, Any]] = field(default_factory=list)
    # 同片分组：多个小地块单位拼成一片大地块时共用一个 patch id，
    # 也就共用一个行动槽——轮到其中任何一个，整片一起结算（见 auras.refresh_auras）。
    # 空字符串 = 独立单位（战斗员永远为空）。
    patch: str = ""

    # ---- 构造 ----

    @classmethod
    def from_template(
        cls,
        template: UnitTemplate,
        unit_id: str,
        *,
        name: str | None = None,
        side: str = "neutral",
        cell: str | None = None,
    ) -> Unit:
        """模板 → 实例：复制初始值。改实例不影响模板。"""
        unit = cls(
            id=unit_id,
            template_id=template.id,
            name=name or template.name or template.id,
            side=side,
            cell=cell,
            image=template.image,
            kind=template.kind,
            auras=[Aura(radius=a.radius, effects=[dict(e) for e in a.effects], label=a.label)
                   for a in template.auras],
            on_death=[dict(e) for e in template.on_death],
            ap_max=Stat(template.ap_max, minimum=0.0),
            # 抗性不设上限：指数公式（2^(−R/50)）自己会收敛，不需要 100 的封顶
            resist=Stat(template.resist, minimum=0.0),
            displace_resist=Stat(template.displace_resist, minimum=0.0),
            initiative=Stat(template.initiative),
            skill_ids=list(template.skill_ids),
        )
        for type_id, amount in template.damage.items():
            unit.damage[type_id] = Stat(amount, minimum=0.0)
        for tag_id in template.tag_ids:
            unit.tags[tag_id] = TagRef(id=tag_id)
        unit.ap = unit.ap_max.value  # 上阵即满行动力
        return unit

    # ---- 伤害积累 ----

    def damage_stat(self, type_id: str) -> Stat:
        """取某类型的伤害积累，没有就建一个（0 起，不会为负）。"""
        if type_id not in self.damage:
            self.damage[type_id] = Stat(0.0, minimum=0.0)
        return self.damage[type_id]

    def add_damage(self, type_id: str, amount: float) -> None:
        self.damage_stat(type_id).bump(amount)
        if amount != 0:
            self.last_damage_type = type_id

    def damage_of(self, type_id: str) -> float:
        stat = self.damage.get(type_id)
        return 0.0 if stat is None else stat.value

    def total_damage(self, types: Iterable[str] | None = None) -> float:
        """伤害合计。`types` 为 None 时合计所有类型。"""
        if types is None:
            return sum(s.value for s in self.damage.values())
        return sum(self.damage[t].value for t in types if t in self.damage)

    # ---- 抗性 / 行动力 ----

    def add_resist(self, delta: float) -> None:
        self.resist.bump(delta)

    def add_ap(self, delta: float) -> None:
        self.ap = float(self.ap) + float(delta)
        self.clamp_ap()

    def clamp_ap(self) -> None:
        self.ap = max(0.0, min(float(self.ap), self.ap_max.value))

    # ---- 标签 ----

    def has_tag(self, tag_id: str) -> bool:
        return tag_id in self.tags

    def add_tag(self, tag: TagRef) -> None:
        """加标签。已有同名标签时按 merge_tag 合并，不会出现两个同 id 实例。"""
        old = self.tags.get(tag.id)
        if old is None:
            self.tags[tag.id] = tag
        else:
            merge_tag(old, tag)

    def refresh_tag(self, tag: TagRef) -> None:
        """只续时间，不叠层。

        地块每回合给上面的人补一次标签（"没离开就一直生效"），
        那种续期不能算叠层——否则站三回合减速就到 +3 了。
        """
        old = self.tags.get(tag.id)
        if old is None:
            self.tags[tag.id] = tag
            return
        if old.duration is None or tag.duration is None:
            old.duration = None
        else:
            old.duration = max(old.duration, tag.duration)

    def remove_tag(self, tag_id: str) -> bool:
        return self.tags.pop(tag_id, None) is not None

    def tick_tags(self) -> list[str]:
        """回合推进，移除到期标签，返回被移除的 id 列表。"""
        expired = [tid for tid, t in self.tags.items() if t.tick()]
        for tid in expired:
            del self.tags[tid]
            clear_passive(self, tid)  # 标签到期，被动加成也要跟着走
        return expired

    # ---- 生死 ----

    def incapacitate(self) -> None:
        """失去战斗能力：从棋盘上摘掉。是否留在棋盘另有规则（OQ-09 定为立即移除）。"""
        self.standing = False
        self.cell = None

    # ---- 序列化 ----

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "template_id": self.template_id,
            "name": self.name,
            "side": self.side,
            "cell": self.cell,
            "pos": list(self.pos) if self.pos is not None else None,
            "standing": self.standing,
            "image": self.image,
            "ap": _num(self.ap),
            "ap_max": self.ap_max.to_dict(),
            "resist": self.resist.to_dict(),
            "displace_resist": self.displace_resist.to_dict(),
            "initiative": self.initiative.to_dict(),
            "damage": {k: s.to_dict() for k, s in self.damage.items()},
            "last_damage_type": self.last_damage_type,
            "tags": [t.to_dict() for t in self.tags.values()],
            "skill_ids": list(self.skill_ids),
            "kind": self.kind,
            "auras": [a.to_dict() for a in self.auras],
            "on_death": [dict(e) for e in self.on_death],
            "patch": self.patch,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Unit:
        if "id" not in data:
            raise ValueError("角色数据缺少 id")
        unit = cls(
            id=data["id"],
            template_id=data.get("template_id", ""),
            name=data.get("name", ""),
            side=data.get("side", "neutral"),
            cell=data.get("cell"),
            pos=tuple(data["pos"]) if data.get("pos") else None,
            standing=bool(data.get("standing", True)),
            image=data.get("image", ""),
            ap=float(data.get("ap", 0)),
            ap_max=Stat.from_dict(data["ap_max"]) if "ap_max" in data else Stat(3.0, minimum=0.0),
            resist=Stat.from_dict(data["resist"]) if "resist" in data else Stat(0.0, minimum=0.0),
            displace_resist=(
                Stat.from_dict(data["displace_resist"])
                if "displace_resist" in data
                else Stat(0.0, minimum=0.0)
            ),
            initiative=Stat.from_dict(data["initiative"]) if "initiative" in data else Stat(),
            damage={k: Stat.from_dict(v) for k, v in data.get("damage", {}).items()},
            last_damage_type=str(data.get("last_damage_type", "")),
            tags={t["id"]: TagRef.from_dict(t) for t in data.get("tags", [])},
            skill_ids=list(data.get("skill_ids", [])),
            kind=str(data.get("kind", "combatant")),
            auras=parse_auras(data),
            on_death=[dict(e) for e in data.get("on_death", [])],
            patch=str(data.get("patch", "")),
        )
        unit.clamp_ap()
        return unit


# --------------------------------------------------------------------------- #
# 载入
# --------------------------------------------------------------------------- #


PASSIVE_STATS = ("resist", "initiative", "ap_max")


def passive_modifier_id(tag_id: str, stat_name: str) -> str:
    """被动加成的修正器 id。约定成这个格式，移除时不用查标签表。"""
    return f"tag:{tag_id}:{stat_name}"


def apply_passive(unit: "Unit", tag_def, stacks: int = 1) -> None:
    """把标签的 `passive_add` 挂成 Stat 修正器（同 id 覆盖，重复施加只会刷新）。"""
    for stat_name, value in (tag_def.passive_add or {}).items():
        if stat_name not in PASSIVE_STATS:
            continue
        stat = getattr(unit, stat_name)
        stat.add_modifier(
            Modifier(
                id=passive_modifier_id(tag_def.id, stat_name),
                kind="add",
                value=float(value) * max(1, stacks),
                source=f"标签「{tag_def.label or tag_def.id}」",
                duration=None,
            )
        )


def clear_passive(unit: "Unit", tag_id: str) -> None:
    """摘掉某个标签带来的所有被动加成。不依赖标签表，所以到期移除也能用。"""
    for stat_name in PASSIVE_STATS:
        getattr(unit, stat_name).remove_modifier(passive_modifier_id(tag_id, stat_name))


def load_template(path: str | Path) -> UnitTemplate:
    return UnitTemplate.from_json(path)


def load_templates(directory: str | Path) -> dict[str, UnitTemplate]:
    """把目录下所有 *.json 读成 {模板id: 模板}。"""
    d = Path(directory)
    if not d.is_dir():
        raise NotADirectoryError(f"不是目录: {d}")
    out: dict[str, UnitTemplate] = {}
    for p in sorted(d.glob("*.json")):
        tpl = UnitTemplate.from_json(p)
        if tpl.id in out:
            raise ValueError(f"角色模板 id 重复: {tpl.id!r}（文件 {p.name}）")
        out[tpl.id] = tpl
    return out
