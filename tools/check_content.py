"""数据体检：把 `data/` 下所有 JSON 的字符串引用对一遍。

为什么要这个脚本
----------------
引擎对"引用了不存在的 id"基本是**宽容**的，宽容到出事时看不出来：

- 地块/角色标签找不到定义时，`hooks._run_one_tag` 只在**有人踩上去、钩子真的触发**
  那一刻往动作日志里写一行「标签 'x' 没有定义，钩子被忽略」。平时完全看不见。
- 技能的 `tag_ids`、角色的 `skill_ids` 只是字符串，解析不到就静默少一个标签/技能。
- `damage_add` 的 `type` 是自由字符串，写错一个字母不会有任何提示。
- `damage_add` 没有 `selector` 参数（它只打单个目标），多写一个 `selector` 会被**静默忽略**，
  看起来像"我做了个 AoE"，其实是单体。

也就是说：手写一批 JSON 时打错一个 id，游戏不报错，只是**悄悄少了个效果**。
这个脚本把这类错误从"玩到那一格才发现"提前到"保存前"。

它检查什么
----------
1. 标签：能否构造成 `TagDef`、`scope` 合法、文件名与 id 一致、钩子时机合法
2. 地形：`terrains.json` 引用的标签存在，且该标签能挂在地块上（`scope` 为 cell/both）
3. 地图：多边形至少 3 点、邻接指向存在的格、`terrain_type` 已登记、地块标签存在且 scope 合法
4. 技能 / 标签钩子 / 地块反应里的每个 op：已注册、必需参数齐、伤害类型已登记、
   未知参数（引擎会静默忽略）单独报出来
5. 角色模板：`tag_ids` / `skill_ids` 引用存在、`image` 文件存在
6. 场景：模板文件存在、技能存在、落点在这张地图上、`side` 在派系表里
7. 孤儿标签：没有任何地方引用的标签（提示用，不算错）

唯一需要人工维护的登记表是 `KNOWN_DAMAGE_TYPES`：引擎目前没有"伤害类型注册表"，类型名就是
自由字符串。加新类型时改这里 + 补一个同名标签文件当显示名（面板靠它显示类型）。

用法
----
    python tools/check_content.py
    python tools/check_content.py --strict     # WARN 也算失败
    python tools/check_content.py --data 别处/data

退出码：0 = 没有 ERROR；1 = 有 ERROR（或 `--strict` 下有 WARN）。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.board import load_board  # noqa: E402
from engine.checks import RULES  # noqa: E402  导入即注册默认判定口径
from engine.effects import OP_REGISTRY  # noqa: E402  导入即注册全部 op
from engine.skill import TARGET_KINDS, Skill  # noqa: E402
from engine.tags import HOOK_TIMINGS, TagDef  # noqa: E402
from engine.unit import UnitTemplate  # noqa: E402

# --------------------------------------------------------------------------- #
# 登记表：唯一需要人工维护的地方
# --------------------------------------------------------------------------- #

# 已登记的伤害类型。加类型 → 改这里 + 补 data/tags/<类型>.json（当显示名）。
KNOWN_DAMAGE_TYPES: tuple[str, ...] = (
    "fire",
    "physical",
    "lightning",
    "mind",
    "poison",
    "rout",
    "frost",
    "holy",
    "shadow",
)

SCOPES = ("unit", "cell", "both")
STAT_NAMES = ("resist", "initiative", "ap_max")  # 见 effects._stat_of
CONDITION_KEYS = ("skill_tag", "damage_type", "caster_has", "target_has", "cell_has")
MODIFIER_OPS = ("param_add", "param_mul", "param_set")

# 每个 op 的必需 / 可选参数。req 缺失 = ERR；出现表外键 = WARN（引擎会静默忽略）
OP_SCHEMA: dict[str, dict[str, tuple[str, ...]]] = {
    "damage_add": {"req": ("type",), "opt": ("amount",)},
    "damage_remove": {"req": (), "opt": ("amount", "type")},
    "resist_add": {"req": (), "opt": ("amount",)},
    "ap_add": {"req": (), "opt": ("amount",)},
    "stat_set": {"req": ("stat", "value"), "opt": ()},
    "stat_modifier": {"req": ("stat", "value"), "opt": ("kind", "duration", "id")},
    "tag_add": {"req": ("tag",), "opt": ("duration", "stacks", "refresh", "params")},
    "tag_remove": {"req": ("tag",), "opt": ()},
    "cell_tag_add": {"req": ("tag",), "opt": ("selector", "duration", "stacks", "params")},
    "cell_tag_remove": {"req": ("tag",), "opt": ("selector",)},
    "grant_skill": {"req": ("skill_id",), "opt": ()},
    "death_check": {"req": ("rule",), "opt": ()},
    "log": {"req": (), "opt": ("text",)},
    "summon": {"req": ("template",), "opt": ("side", "at", "offset")},
    "despawn": {"req": (), "opt": ("target",)},
    "area": {"req": ("radius", "effects"), "opt": ()},
}

DATA = ROOT / "data"


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class Finding:
    level: str  # ERR / WARN / INFO
    code: str
    where: str
    msg: str


@dataclass(slots=True)
class Report:
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: str, code: str, where: str, msg: str) -> None:
        self.findings.append(Finding(level, code, where, msg))

    def err(self, code: str, where: str, msg: str) -> None:
        self.add("ERR", code, where, msg)

    def warn(self, code: str, where: str, msg: str) -> None:
        self.add("WARN", code, where, msg)

    def info(self, code: str, where: str, msg: str) -> None:
        self.add("INFO", code, where, msg)

    def count(self, level: str) -> int:
        return sum(1 for f in self.findings if f.level == level)


def rel(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def read_json(path: Path, rep: Report) -> Any | None:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        rep.warn(
            "W-BOM",
            rel(path),
            "文件带 BOM（读取器用 utf-8-sig，能读；但项目约定不写 BOM）",
        )
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:  # noqa: BLE001  这里就是要兜住所有解析问题
        rep.err("E-JSON", rel(path), f"不是合法 JSON：{exc}")
        return None


# --------------------------------------------------------------------------- #
# 公共校验件
# --------------------------------------------------------------------------- #


def check_when(
    rep: Report,
    where: str,
    when: Any,
    usage: dict[str, list[str]],
    tags: dict[str, Any] | None = None,
) -> None:
    """`when` 有两种写法：单个字典（一个键），或字典列表（= AND）。"""
    if when is None:
        return
    if isinstance(when, list):
        if not when:
            rep.warn("W-WHEN", where, "when 是空列表，等价于无条件")
        for i, item in enumerate(when):
            if not isinstance(item, dict) or len(item) != 1:
                rep.err(
                    "E-WHEN",
                    f"{where}[{i}]",
                    f"列表里的每一项都必须是单键字典：{item!r}",
                )
                continue
            check_when(rep, f"{where}[{i}]", item, usage, tags)
        return
    if not isinstance(when, dict):
        rep.err("E-WHEN", where, f"when 必须是字典或字典列表：{when!r}")
        return
    if len(when) != 1:
        rep.err("E-WHEN", where, f"单个 when 字典只能有一个条件键（多条件请写成列表）：{when!r}")
        return
    key, expected = next(iter(when.items()))
    if key not in CONDITION_KEYS:
        rep.err("E-WHEN", where, f"未知的 when 条件 {key!r}（支持 {list(CONDITION_KEYS)}）")
        return
    if key in ("caster_has", "target_has", "cell_has") and isinstance(expected, str):
        usage.setdefault(expected, []).append(f"{where} when")
        if tags is not None:
            scope = _tag_scope(tags, expected)
            if scope is None:
                rep.err("E-REF", where, f"when 里的标签 {expected!r} 不存在")
            elif key == "cell_has" and scope not in ("cell", "both"):
                rep.err(
                    "E-SCOPE",
                    where,
                    f"cell_has 只能查地块标签，而 {expected!r} 的 scope 是 {scope}",
                )
    if key == "damage_type" and expected not in KNOWN_DAMAGE_TYPES:
        rep.warn(
            "W-TYPE",
            where,
            f"when 里的伤害类型 {expected!r} 未登记（新类型请改 KNOWN_DAMAGE_TYPES）",
        )


def check_effect_list(
    rep: Report,
    where: str,
    effects: Any,
    *,
    kind: str,
    tags: dict[str, Any],
    skills: dict[str, Any],
    units: dict[str, Any],
    usage: dict[str, list[str]],
    type_usage: dict[str, int],
) -> None:
    """一串效果。`kind="effects"` 走 op 表；`kind="modifiers"` 走 param_* 指令。"""
    if effects is None:
        return
    if not isinstance(effects, list):
        rep.err("E-EFFECTS", where, f"效果必须是一个列表（实际 {type(effects).__name__}）")
        return
    for i, eff in enumerate(effects):
        loc = f"{where}[{i}]"
        if not isinstance(eff, dict):
            rep.err("E-EFFECTS", loc, "效果不是字典")
            continue
        check_when(rep, loc, eff.get("when"), usage, tags)

        if kind == "modifiers":
            check_modifier(rep, loc, eff)
            continue

        op = eff.get("op")
        if not isinstance(op, str):
            rep.err("E-OP", loc, "效果缺少字符串 op")
            continue
        if op not in OP_REGISTRY:
            rep.err(
                "E-OP",
                loc,
                f"op {op!r} 没有注册（已注册：{sorted(OP_REGISTRY)}；"
                "想写自定义逻辑只能挂在 reactions 或用已注册 op 组合）",
            )
            continue
        if op == "stat_modifier" and not eff.get("id"):
            rep.err(
                "E-MODID",
                loc,
                "stat_modifier 必须写 id（例：exposed:resist）。不写会退化成 "
                "'effect:<属性>'，两个来源互相覆盖、到期时一起消失",
            )

        schema = OP_SCHEMA.get(op, {"req": (), "opt": ()})
        allowed = set(schema["req"]) | set(schema["opt"]) | {"op", "when"}
        for key in schema["req"]:
            if eff.get(key) is None:
                rep.err("E-PARAM", loc, f"op {op!r} 缺少必需参数 {key!r}")
        extra = [k for k in eff if k not in allowed]
        if extra:
            rep.warn(
                "W-PARAM",
                loc,
                f"op {op!r} 有未识别参数 {extra}（引擎会静默忽略，确认不是键名写错）",
            )

        if op == "damage_add":
            _check_damage_add(rep, loc, eff, tags, usage, type_usage)
        elif op in ("stat_set", "stat_modifier"):
            stat = eff.get("stat")
            if isinstance(stat, str) and stat not in STAT_NAMES:
                rep.warn(
                    "W-STAT",
                    loc,
                    f"数值名 {stat!r} 不在 {list(STAT_NAMES)} 里（行动力请用 ap_add）",
                )
        elif op in ("tag_add", "tag_remove"):
            _check_tag_ref(rep, loc, eff.get("tag"), tags, usage, want=("unit", "both"))
        elif op in ("cell_tag_add", "cell_tag_remove"):
            _check_tag_ref(rep, loc, eff.get("tag"), tags, usage, want=("cell", "both"))
            selector = eff.get("selector", "target_cell")
            if not isinstance(selector, str) or not _selector_ok(selector):
                rep.err(
                    "E-SELECTOR",
                    loc,
                    f"地块选择器 {selector!r} 非法"
                    "（支持 target_cell / self_cell / adjacent / range:n）",
                )
        elif op == "grant_skill":
            skill_id = eff.get("skill_id")
            if isinstance(skill_id, str) and skill_id not in skills:
                rep.err("E-REF", loc, f"技能 {skill_id!r} 不存在（data/skills/ 下没有）")
        elif op == "death_check":
            rule = eff.get("rule")
            if isinstance(rule, str) and rule not in RULES:
                rep.err(
                    "E-RULE",
                    loc,
                    f"判定口径 {rule!r} 没有注册（已注册：{sorted(RULES)}）",
                )
        elif op == "summon":
            template = eff.get("template")
            if isinstance(template, str) and template not in units:
                rep.err(
                    "E-REF",
                    loc,
                    f"召唤模板 {template!r} 不存在（data/units/ 下没有）",
                )
        elif op == "area":
            radius = eff.get("radius")
            if not isinstance(radius, (int, float)) or radius <= 0:
                rep.err(
                    "E-PARAM",
                    loc,
                    f"area 的 radius 必须是正数，收到 {radius!r}",
                )
            # 范围 op 里还嵌着一层效果链：递归检查，否则里面写错一个 op 体检看不见
            check_effect_list(
                rep,
                f"{loc} effects",
                eff.get("effects"),
                kind="effects",
                tags=tags,
                skills=skills,
                units=units,
                usage=usage,
                type_usage=type_usage,
            )


def _check_damage_add(
    rep: Report,
    loc: str,
    eff: dict[str, Any],
    tags,
    usage: dict[str, list[str]],
    type_usage: dict[str, int],
) -> None:
    dtype = eff.get("type")
    if isinstance(dtype, str):
        type_usage[dtype] = type_usage.get(dtype, 0) + 1
        # 类型名会去查同名标签当显示名，这算"被引用"，否则 poison.json 这类会误报孤儿
        usage.setdefault(dtype, []).append(f"{loc} damage_add.type")
        if dtype not in KNOWN_DAMAGE_TYPES:
            rep.warn(
                "W-TYPE",
                loc,
                f"伤害类型 {dtype!r} 未登记（新类型请改 KNOWN_DAMAGE_TYPES）",
            )
        if dtype not in tags:
            rep.warn(
                "W-TYPE",
                loc,
                f"伤害类型 {dtype!r} 没有同名标签文件，面板上没有显示名",
            )
    amount = eff.get("amount")
    if amount is None:
        rep.warn("W-PARAM", loc, "damage_add 没写 amount，引擎按 0 处理")
    elif isinstance(amount, bool) or not isinstance(amount, (int, float)):
        rep.err("E-PARAM", loc, f"damage_add 的 amount 必须是数字：{amount!r}")


def _tag_scope(tags: dict[str, Any], tag_id: str) -> str | None:
    entry = tags.get(tag_id)
    if entry is None:
        return None
    raw = entry[1] if isinstance(entry, tuple) else entry
    return raw.get("scope") or "unit"


def _check_tag_ref(
    rep: Report,
    loc: str,
    tag_id: Any,
    tags: dict[str, Any],
    usage: dict[str, list[str]],
    *,
    want: tuple[str, ...],
) -> None:
    if not isinstance(tag_id, str):
        return
    usage.setdefault(tag_id, []).append(loc)
    scope = _tag_scope(tags, tag_id)
    if scope is None:
        rep.err("E-REF", loc, f"标签 {tag_id!r} 不存在（data/tags/ 下没有）")
        return
    if scope not in want:
        rep.err("E-SCOPE", loc, f"标签 {tag_id!r} 的 scope 是 {scope}，不能挂到这里")


def _selector_ok(selector: str) -> bool:
    if selector in ("target_cell", "self_cell", "adjacent"):
        return True
    if selector.startswith("range:"):
        rest = selector.split(":", 1)[1]
        return rest.isdigit()
    return False


def check_modifier(rep: Report, where: str, instr: dict[str, Any]) -> None:
    """`on_incoming_skill` 里只能是 param_add / param_mul / param_set。"""
    op = instr.get("op")
    if op not in MODIFIER_OPS:
        rep.err(
            "E-OP",
            where,
            f"出手/挨打修正里只允许 {list(MODIFIER_OPS)}，实际是 {op!r}"
            "（这里只能改参数，办事请用 reactions）",
        )
        return
    if instr.get("field") is None:
        rep.err("E-PARAM", where, f"{op} 缺少必需参数 'field'")
    elif instr.get("field") != "amount":
        rep.warn("W-PARAM", where, f"{op} 作用于 field={instr.get('field')!r}，确认引擎用得到")
    value = instr.get("value")
    if value is None:
        rep.err("E-PARAM", where, f"{op} 缺少必需参数 'value'")
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        rep.err("E-PARAM", where, f"{op} 的 value 必须是数字：{value!r}")


# --------------------------------------------------------------------------- #
# 加载 + 逐类检查
# --------------------------------------------------------------------------- #


def load_dir(directory: Path, rep: Report) -> dict[str, tuple[Path, dict[str, Any]]]:
    """读一个目录下所有 *.json，按文件里的 `id` 建索引。"""
    out: dict[str, tuple[Path, dict[str, Any]]] = {}
    if not directory.is_dir():
        rep.err("E-DIR", rel(directory), "目录不存在")
        return out
    for path in sorted(directory.glob("*.json")):
        raw = read_json(path, rep)
        if raw is None:
            continue
        if not isinstance(raw, dict):
            rep.err("E-JSON", rel(path), "顶层必须是一个对象")
            continue
        data_id = raw.get("id")
        if not isinstance(data_id, str) or not data_id:
            rep.err("E-ID", rel(path), "缺少 id")
            continue
        if data_id != path.stem:
            rep.warn("W-NAME", rel(path), f"文件名 {path.stem!r} 与 id {data_id!r} 不一致")
        if data_id in out:
            rep.err("E-DUP", rel(path), f"id {data_id!r} 与 {rel(out[data_id][0])} 重复")
            continue
        out[data_id] = (path, raw)
    return out


def check_tags(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    skills: dict[str, tuple[Path, dict[str, Any]]],
    units: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
    type_usage: dict[str, int],
) -> None:
    for tag_id, (path, raw) in tags.items():
        where = rel(path)
        scope = raw.get("scope") or "unit"
        if scope not in SCOPES:
            rep.err("E-SCOPE", where, f"scope {scope!r} 非法（只支持 {list(SCOPES)}）")
        if not str(raw.get("label") or "").strip():
            rep.warn("W-LABEL", where, f"标签 {tag_id!r} 没有显示名（面板会显示裸 id）")
        try:
            TagDef.from_dict(raw)
        except Exception as exc:  # noqa: BLE001
            rep.err("E-SCHEMA", where, f"构造 TagDef 失败：{exc}")
            continue

        for timing, effects in (raw.get("hooks") or {}).items():
            loc = f"{where} hooks.{timing}"
            if timing not in HOOK_TIMINGS:
                rep.err("E-HOOK", loc, f"钩子时机非法（只支持 {list(HOOK_TIMINGS)}）")
                continue
            # 两个方向都是"改参数"而不是"办事"：on_incoming（挨打方）/ on_outgoing（出手方）
            kind = (
                "modifiers"
                if timing in ("on_incoming_skill", "on_outgoing_skill")
                else "effects"
            )
            check_effect_list(
                rep,
                loc,
                effects,
                kind=kind,
                tags=tags,
                skills=skills,
                units=units,
                usage=usage,
                type_usage=type_usage,
            )

        for i, reaction in enumerate(raw.get("reactions") or []):
            loc = f"{where} reactions[{i}]"
            if not isinstance(reaction, dict):
                rep.err("E-SCHEMA", loc, "反应不是字典")
                continue
            check_when(rep, loc, reaction.get("when"), usage, tags)
            check_effect_list(
                rep,
                f"{loc}.effects",
                reaction.get("effects"),
                kind="effects",
                tags=tags,
                skills=skills,
                units=units,
                usage=usage,
                type_usage=type_usage,
            )


def check_terrains(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
) -> set[str]:
    """检查 terrains.json，顺便返回登记过的地形 id 集合。"""
    path = DATA / "terrains.json"
    if not path.is_file():
        rep.err("E-FILE", rel(path), "缺少 terrains.json")
        return set()
    raw = read_json(path, rep)
    if raw is None:
        return set()
    items = raw.get("terrains")
    if not isinstance(items, list):
        rep.err("E-SCHEMA", rel(path), "缺少 terrains 列表")
        return set()

    seen: set[str] = set()
    for i, item in enumerate(items):
        loc = f"{rel(path)} terrains[{i}]"
        if not isinstance(item, dict):
            rep.err("E-SCHEMA", loc, "不是字典")
            continue
        tid = item.get("id")
        if not isinstance(tid, str) or not tid:
            rep.err("E-ID", loc, "缺少 id")
            continue
        if tid in seen:
            rep.err("E-DUP", loc, f"地形 id {tid!r} 重复")
        seen.add(tid)
        if not str(item.get("label") or "").strip():
            rep.warn("W-LABEL", loc, f"地形 {tid!r} 没有显示名")
        weight = item.get("weight", 1)
        if isinstance(weight, bool) or not isinstance(weight, int) or weight < 0:
            rep.err("E-SCHEMA", loc, f"weight 必须是非负整数：{weight!r}")
        for tag_id in item.get("tags") or []:
            if not isinstance(tag_id, str):
                rep.err("E-SCHEMA", loc, f"tags 里混了非字符串：{tag_id!r}")
                continue
            _check_tag_ref(rep, loc, tag_id, tags, usage, want=("cell", "both"))
    return seen


def check_maps(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    terrains: set[str],
    units: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
) -> dict[str, set[str]]:
    """返回 {数据目录内的地图相对路径: 格 id 集合}，场景检查要用。"""
    cells_by_map: dict[str, set[str]] = {}
    for path in sorted((DATA / "maps").glob("*.json")):
        where = rel(path)
        errors_before = rep.count("ERR")
        raw = read_json(path, rep)
        if raw is None:
            continue
        cells = raw.get("cells")
        if not isinstance(cells, list) or not cells:
            rep.err("E-SCHEMA", where, "缺少非空的 cells 列表")
            continue

        ids: set[str] = set()
        for i, cell in enumerate(cells):
            loc = f"{where} cells[{i}]"
            if not isinstance(cell, dict):
                rep.err("E-SCHEMA", loc, "不是字典")
                continue
            cid = cell.get("id")
            if not isinstance(cid, str) or not cid:
                rep.err("E-ID", loc, "缺少 id")
                continue
            if cid in ids:
                rep.err("E-DUP", loc, f"格 id {cid!r} 重复")
            ids.add(cid)
            poly = cell.get("polygon")
            if not isinstance(poly, list) or len(poly) < 3:
                rep.err("E-POLY", loc, f"多边形至少 3 个点：{poly!r}")
            if not str(cell.get("label") or "").strip():
                rep.warn("W-LABEL", f"{where} {cid}", "格没有名字")
            terrain_type = cell.get("terrain_type")
            if terrain_type and terrain_type not in terrains:
                rep.err("E-REF", loc, f"地形类型 {terrain_type!r} 没在 terrains.json 里登记")
            for tag_id in cell.get("tags") or []:
                _check_tag_ref(rep, loc, tag_id, tags, usage, want=("cell", "both"))
            # 新写法：格子上写的地块**模板**。校验它存在且是 zone，
            # 否则开局生成地块时会静默少一块地。
            for tile_id in cell.get("tiles") or []:
                where_tile = f"{loc} tiles"
                entry = units.get(tile_id) if isinstance(units, dict) else None
                if entry is None:
                    rep.err("E-REF", where_tile, f"地块模板 {tile_id!r} 不存在（data/units/ 下没有）")
                    continue
                raw_tpl = entry[1] if isinstance(entry, tuple) else {}
                if raw_tpl.get("kind") != "zone":
                    rep.err(
                        "E-SCOPE",
                        where_tile,
                        f"地块模板 {tile_id!r} 的 kind 不是 zone，不能当地块用",
                    )

        for i, cell in enumerate(cells):
            if not isinstance(cell, dict):
                continue
            for nb in cell.get("neighbors") or []:
                if not isinstance(nb, str):
                    rep.err("E-SCHEMA", f"{where} cells[{i}]", f"邻居不是字符串：{nb!r}")
                elif nb not in ids:
                    rep.err("E-REF", f"{where} cells[{i}]", f"邻居 {nb!r} 不存在于本图")

        cells_by_map[f"maps/{path.name}"] = ids

        # 内容味道查完了，最后让引擎自己当守门人（读不读得进去）
        if rep.count("ERR") == errors_before:
            try:
                load_board(path)
            except Exception as exc:  # noqa: BLE001
                rep.err("E-BOARD", where, f"引擎读不了这张图：{exc}")
    return cells_by_map


def check_skills(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    skills: dict[str, tuple[Path, dict[str, Any]]],
    units: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
    type_usage: dict[str, int],
) -> None:
    for skill_id, (path, raw) in skills.items():
        where = rel(path)
        if not str(raw.get("name") or "").strip():
            rep.warn("W-LABEL", where, f"技能 {skill_id!r} 没有名字")
        try:
            Skill.from_dict(raw)
        except Exception as exc:  # noqa: BLE001
            rep.err("E-SCHEMA", where, f"构造 Skill 失败：{exc}")
            continue
        for kind in raw.get("target_kinds") or []:
            if kind not in TARGET_KINDS:
                rep.err(
                    "E-KIND", where, f"目标类型 {kind!r} 非法（只支持 {list(TARGET_KINDS)}）"
                )
        for tag_id in raw.get("tag_ids") or []:
            # 技能标签只是"这是什么样的招"，不需要 scope 检查
            usage.setdefault(tag_id, []).append(f"{where} tag_ids")
            if tag_id not in tags:
                rep.err("E-REF", where, f"技能标签 {tag_id!r} 不存在（data/tags/ 下没有）")
        check_effect_list(
            rep,
            f"{where} effects",
            raw.get("effects"),
            kind="effects",
            tags=tags,
            skills=skills,
            units=units,
            usage=usage,
            type_usage=type_usage,
        )


def check_units(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    skills: dict[str, tuple[Path, dict[str, Any]]],
    units: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
    type_usage: dict[str, int],
) -> None:
    for unit_id, (path, raw) in units.items():
        where = rel(path)
        if not str(raw.get("name") or "").strip():
            rep.warn("W-LABEL", where, f"角色模板 {unit_id!r} 没有名字")
        try:
            tpl = UnitTemplate.from_dict(raw)
        except Exception as exc:  # noqa: BLE001
            rep.err("E-SCHEMA", where, f"构造 UnitTemplate 失败：{exc}")
            continue
        for tag_id in tpl.tag_ids:
            usage.setdefault(tag_id, []).append(f"{where} tag_ids")
            scope = _tag_scope(tags, tag_id)
            if scope is None:
                rep.err("E-REF", where, f"角色标签 {tag_id!r} 不存在（data/tags/ 下没有）")
                continue
            if scope not in ("unit", "both"):
                rep.err("E-SCOPE", where, f"标签 {tag_id!r} 的 scope 是 {scope}，挂不到角色上")
        for skill_id in tpl.skill_ids:
            if skill_id not in skills:
                rep.err("E-REF", where, f"技能 {skill_id!r} 不存在（data/skills/ 下没有）")
        if tpl.image:
            if not (path.parent / tpl.image).resolve().is_file():
                rep.err("E-REF", where, f"图片文件不存在：{tpl.image!r}")
        if not 0 <= tpl.resist <= 100:
            rep.warn("W-RANGE", where, f"死亡抗性 {tpl.resist} 不在 0–100，引擎会截断")
        if not 0 <= tpl.displace_resist <= 100:
            rep.warn(
                "W-RANGE",
                where,
                f"位移抗性 {tpl.displace_resist} 不在 0–100，引擎会截断",
            )

        # 光环与死亡效果：和技能效果是同一套 op，必须过同一套校验。
        # 漏了这段的话，"光环里写错一个 op 名"要到玩家走到那块地上才炸。
        for i, aura in enumerate(raw.get("auras") or []):
            if not isinstance(aura, dict):
                rep.err("E-SCHEMA", where, f"第 {i} 条光环不是字典")
                continue
            radius = aura.get("radius")
            if not isinstance(radius, (int, float)) or radius <= 0:
                rep.err(
                    "E-PARAM",
                    where,
                    f"第 {i} 条光环的 radius 必须是正数，收到 {radius!r}",
                )
            check_effect_list(
                rep,
                f"{where} auras[{i}].effects",
                aura.get("effects"),
                kind="effects",
                tags=tags,
                skills=skills,
                units=units,
                usage=usage,
                type_usage=type_usage,
            )
        check_effect_list(
            rep,
            f"{where} on_death",
            raw.get("on_death"),
            kind="effects",
            tags=tags,
            skills=skills,
            units=units,
            usage=usage,
            type_usage=type_usage,
        )


def check_scenarios(
    rep: Report,
    skills: dict[str, tuple[Path, dict[str, Any]]],
    cells_by_map: dict[str, set[str]],
) -> None:
    for path in sorted((DATA / "scenarios").glob("*.json")):
        where = rel(path)
        raw = read_json(path, rep)
        if raw is None:
            continue
        map_ref = raw.get("map")
        if not isinstance(map_ref, str):
            rep.err("E-SCHEMA", where, "缺少 map")
            continue
        if not (DATA / map_ref).is_file():
            rep.err("E-REF", where, f"地图文件不存在：{map_ref!r}")
            continue
        cells = cells_by_map.get(map_ref)
        if cells is None:
            continue  # 地图自己有问题，上面已经报过

        faction_ids: set[str] = set()
        faction_ref = raw.get("factions")
        if faction_ref:
            fpath = DATA / faction_ref
            if not fpath.is_file():
                rep.err("E-REF", where, f"派系文件不存在：{faction_ref!r}")
            else:
                fraw = read_json(fpath, rep) or {}
                for item in fraw.get("factions") or []:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        faction_ids.add(item["id"])

        seen: set[str] = set()
        for i, unit in enumerate(raw.get("units") or []):
            loc = f"{where} units[{i}]"
            if not isinstance(unit, dict):
                rep.err("E-SCHEMA", loc, "不是字典")
                continue
            uid = unit.get("id")
            if not isinstance(uid, str) or not uid:
                rep.err("E-ID", loc, "缺少 id")
            elif uid in seen:
                rep.err("E-DUP", loc, f"棋子 id {uid!r} 重复")
            else:
                seen.add(uid)
            tpl_ref = unit.get("template")
            if not isinstance(tpl_ref, str):
                rep.err("E-SCHEMA", loc, "缺少 template")
            elif not (DATA / tpl_ref).is_file():
                rep.err("E-REF", loc, f"角色模板文件不存在：{tpl_ref!r}")
            cell = unit.get("cell")
            if cell not in cells:
                rep.err("E-REF", loc, f"落点 {cell!r} 不在这张地图上")
            side = unit.get("side")
            # 区域不属于任何派系，别用派系表校验它
            is_zone = False
            if isinstance(tpl_ref, str) and (DATA / tpl_ref).is_file():
                tpl_raw = read_json(DATA / tpl_ref, rep) or {}
                is_zone = tpl_raw.get("kind") == "zone"
            if not is_zone and side is not None and faction_ids and side not in faction_ids:
                rep.err("E-REF", loc, f"派系 {side!r} 不在派系表 {sorted(faction_ids)} 里")
            for skill_id in unit.get("skill_ids") or []:
                if skill_id not in skills:
                    rep.err("E-REF", loc, f"技能 {skill_id!r} 不存在（data/skills/ 下没有）")


def report_orphans(
    rep: Report,
    tags: dict[str, tuple[Path, dict[str, Any]]],
    usage: dict[str, list[str]],
) -> None:
    orphans = sorted(t for t in tags if t not in usage)
    if orphans:
        rep.info(
            "I-ORPHAN",
            "data/tags/",
            f"{len(orphans)} 个标签没有任何地方引用：{orphans}",
        )


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def run(data_dir: Path) -> Report:
    """对 `data_dir` 跑一遍全量检查，返回报告（方便测试直接调用）。"""
    global DATA
    DATA = data_dir
    rep = Report()
    usage: dict[str, list[str]] = {}
    type_usage: dict[str, int] = {}

    tags = load_dir(DATA / "tags", rep)
    skills = load_dir(DATA / "skills", rep)
    units = load_dir(DATA / "units", rep)

    check_tags(rep, tags, skills, units, usage, type_usage)
    terrains = check_terrains(rep, tags, usage)
    cells_by_map = check_maps(rep, tags, terrains, units, usage)
    check_skills(rep, tags, skills, units, usage, type_usage)
    check_units(rep, tags, skills, units, usage, type_usage)
    check_scenarios(rep, skills, cells_by_map)
    report_orphans(rep, tags, usage)

    rep.info(
        "I-COUNT",
        "data/",
        f"标签 {len(tags)} / 技能 {len(skills)} / 模板 {len(units)} / 地形 {len(terrains)}",
    )
    if type_usage:
        used = ", ".join(f"{k}×{v}" for k, v in sorted(type_usage.items()))
        rep.info("I-TYPES", "data/", f"用到的伤害类型：{used}")
        unused = [t for t in KNOWN_DAMAGE_TYPES if t not in type_usage]
        if unused:
            rep.info("I-TYPES", "data/", f"登记了但没人用：{', '.join(unused)}")
    return rep


def _print(rep: Report) -> None:
    order = {"ERR": 0, "WARN": 1, "INFO": 2}
    for f in sorted(rep.findings, key=lambda f: (order[f.level], f.where, f.msg)):
        print(f"[{f.level:<4}] {f.code:<10} {f.where}: {f.msg}")
    print("-" * 72)
    print(f"ERROR {rep.count('ERR')}  WARN {rep.count('WARN')}  INFO {rep.count('INFO')}")
    if rep.count("ERR") == 0 and rep.count("WARN") == 0:
        print("干净。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="data/ 引用体检")
    parser.add_argument("--data", default=str(DATA), help="数据目录（默认 data/）")
    parser.add_argument("--strict", action="store_true", help="WARN 也算失败")
    parser.add_argument("-q", "--quiet", action="store_true", help="只输出 ERROR")
    args = parser.parse_args(argv)

    data_dir = Path(args.data).resolve()
    if not data_dir.is_dir():
        print(f"数据目录不存在：{data_dir}")
        return 1

    rep = run(data_dir)
    if args.quiet:
        errors = [f for f in rep.findings if f.level == "ERR"]
        for f in errors:
            print(f"[ERR ] {f.code:<10} {f.where}: {f.msg}")
        print(f"ERROR {len(errors)}")
    else:
        _print(rep)

    if rep.count("ERR") or (args.strict and rep.count("WARN")):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
