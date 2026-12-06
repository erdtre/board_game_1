"""本地开发服务器：静态页面 + JSON 接口。

为什么不用 FastAPI
------------------
整个服务器只有三个接口，用标准库 `http.server` 就够，**零第三方依赖**——
不用装包、不用管虚拟环境、不会被沙箱的装包权限卡住。
以后要换成 FastAPI，接口形状不用改，只换这一层。

接口
----
GET  /api/state        当前局面（给前端渲染用的"扁平视图"，不是原始存档）
POST /api/move         {"unit_id": "...", "dest": "c"}
POST /api/skill        {"caster_id": "...", "skill_id": "...", "target_cell": "b"}
POST /api/reset        重开 demo 场景
GET  /assets/...        data/ 下的图片等静态资源

视图为什么在服务端算
--------------------
数值有 base + 修正器，实际值要用 Python 的 `Stat.value` 算。如果让 JS 再算一遍，
就会有两份实现，迟早对不上。所以服务端只把"算好的显示值"发给前端，
前端只管画——它的 JS 里一条规则都没有。

启动
----
    python server.py            # 默认 127.0.0.1:8123
    python server.py 9000       # 指定端口
"""

from __future__ import annotations

import json
import mimetypes
import random
import re
import shutil
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine.board import Board, load_board  # noqa: E402
from engine.geometry import compute_neighbors  # noqa: E402
from engine.checks import RULES as CHECK_RULES  # noqa: E402
from engine.factions import load_factions, outcome  # noqa: E402
from engine.history import History  # noqa: E402
from engine.scenario import build_state, load_scenario  # noqa: E402
from engine.skill import load_skills, valid_targets  # noqa: E402
from engine.tags import load_tags  # noqa: E402
from engine.turn import begin_round, begin_turn, end_round, end_turn, is_round_over  # noqa: E402
from engine.unit import load_templates  # noqa: E402

DATA = ROOT / "data"
WEB = ROOT / "web"
SCENARIO = DATA / "scenarios" / "demo.json"
HOST = "127.0.0.1"
DEFAULT_PORT = 8123

BACKUP_KEEP = 10      # 每个文件最多保留几份备份
UNDO_LIMIT = 20        # 撤销栈深度

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


def _round(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 1)


class _PreviewRandom(random.Random):
    """试算专用随机源：永远掷出不可能致死的点数。

    为什么这样做：试算要展示"完整的效果链"。如果这一掷恰好判死，
    后续效果会被跳过（GAP-05 的规则），你就看不到完整数值了。
    真实掷骰留到真正施放的时候——试算只给概率，不给结果。
    """

    def randint(self, a: int, b: int) -> int:  # noqa: D102
        return b + 1


TARGET_KIND_LABELS = {"self": "自身", "other": "其他角色", "empty": "空地"}

# 伤害类型的中文名。数据里仍然用 ASCII id，显示时翻一下。
DAMAGE_LABELS = {
    "physical": "物理",
    "fire": "火焰",
    "poison": "中毒",
    "mind": "心灵",
    "rout": "溃逃",
}

FIELD_LABELS = {"amount": "数值", "damage": "数值"}
MOD_SYMBOLS = {"param_add": "+", "param_mul": "×", "param_set": "="}


def _tag_label(tag_id: str, book) -> str:
    tag_def = book.get(tag_id) if book else None
    return (tag_def.label if tag_def else "") or tag_id


def _describe_condition(cond: dict | None, book) -> str:
    if not cond:
        return "无条件"
    key, value = next(iter(cond.items()))
    if key == "skill_tag":
        return f"被带「{_tag_label(value, book)}」标签的技能命中时"
    if key == "damage_type":
        return f"受到「{DAMAGE_LABELS.get(value, value)}」类型的伤害时"
    if key == "caster_has":
        return f"施法者带「{_tag_label(value, book)}」时"
    if key == "target_has":
        return f"自身带「{_tag_label(value, book)}」时"
    return f"条件 {key}={value}"


def _describe_modifier(instr: dict, book) -> str:
    """把一条 on_incoming_skill 指令翻成人话。"""
    if instr.get("op") == "run":
        return f"执行自定义规则「{instr.get('run')}」"
    field_label = FIELD_LABELS.get(instr.get("field"), instr.get("field"))
    symbol = MOD_SYMBOLS.get(instr.get("op"), f"{instr.get('op')} ")
    cond = instr.get("when") or {}
    if "damage_type" in cond:
        body = f"这段伤害的{field_label} {symbol} {instr.get('value')}"
    else:
        body = f"技能的{field_label} {symbol} {instr.get('value')}"
    return f"{_describe_condition(cond, book)}：{body}" if cond else body


def _describe_effect(effect: dict, book) -> str:
    """把一个 op 翻成人话。

    放在服务端而不是前端：op 的语义只应该有一份实现。
    前端要是自己翻译，就又多了一处会跟引擎走偏的地方。
    """
    op = effect.get("op", "")
    amount = effect.get("amount", 0)

    def tag_label(tag_id: str) -> str:
        tag_def = book.get(tag_id) if book else None
        return (tag_def.label if tag_def else "") or tag_id

    if op == "damage_add":
        verb = "施加" if amount >= 0 else "减少"
        type_id = effect.get("type", "?")
        type_label = DAMAGE_LABELS.get(type_id, type_id)
        return f"{verb} {abs(amount)} 点 {type_label} 伤害积累"
    if op == "resist_add":
        sign = "+" if amount >= 0 else ""
        return f"死亡抗性 {sign}{amount}"
    if op == "ap_add":
        sign = "+" if amount >= 0 else ""
        return f"行动力 {sign}{amount}"
    if op == "stat_set":
        names = {"resist": "死亡抗性", "initiative": "先攻值", "ap_max": "行动力上限"}
        return f"{names.get(effect.get('stat'), effect.get('stat'))} 设为 {effect.get('value')}"
    if op == "tag_add":
        dur = effect.get("duration")
        suffix = f"（{dur} 回合）" if dur else ""
        return f"附加标签「{tag_label(effect.get('tag', ''))}」{suffix}"
    if op == "tag_remove":
        return f"移除标签「{tag_label(effect.get('tag', ''))}」"
    if op == "cell_tag_add":
        selector = effect.get("selector", "target_cell")
        where = {
            "target_cell": "目标格",
            "self_cell": "自身所在格",
            "adjacent": "所有相邻格",
        }.get(selector, f"{selector} 内的格")
        return f"给{where}附加地块标签「{tag_label(effect.get('tag', ''))}」"
    if op == "death_check":
        rule_id = effect.get("rule", "")
        rule = CHECK_RULES.get(rule_id)
        return f"进行一次「{rule.label if rule else rule_id}」判定"
    if op == "stat_modifier":
        names = {"resist": "死亡抗性", "initiative": "先攻值", "ap_max": "行动力上限"}
        dur = effect.get("duration")
        suffix = f"（{dur} 回合）" if dur else "（永久）"
        return f"{names.get(effect.get('stat'), effect.get('stat'))} {effect.get('kind', 'add')} {effect.get('value')}{suffix}"
    if op == "grant_skill":
        return f"授予技能 {effect.get('skill_id')}"
    if op == "log":
        return str(effect.get("text", ""))
    return f"{op} {effect}"


class Session:
    """一局游戏，加上它依赖的技能表、标签表。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.skills = load_skills(DATA / "skills")
        self.book = load_tags(DATA / "tags")
        self.templates = load_templates(DATA / "units")
        self.state = load_scenario(SCENARIO, DATA)
        self.scenario_file = SCENARIO.stem
        self.history = History(limit=UNDO_LIMIT)

    def reset(self) -> None:
        self.history.record(self.state)
        path = DATA / "scenarios" / f"{self.scenario_file}.json"
        self.state = load_scenario(path if path.is_file() else SCENARIO, DATA)

    # ---- 备份 ----

    def _backup(self, path: Path) -> str | None:
        """覆盖前先把旧文件复制一份。

        编辑器的保存是**直接覆盖**的，一次误点就没了。备份放
        `data/backups/<目录>/<名字>.<时间戳>.json`，不自动清理。
        """
        if not path.is_file():
            return None
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target_dir = DATA / "backups" / path.parent.name
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{path.stem}.{stamp}{path.suffix}"
        shutil.copy2(path, target)
        self._prune_backups(target_dir, path.stem, path.suffix)
        return str(target)

    def _prune_backups(self, directory: Path, stem: str, suffix: str) -> None:
        """只保留最近 BACKUP_KEEP 份，超出的按修改时间删最旧的。

        按"文件名前缀"分组：maps/ 下的 voronoi_map 和 test_map 各算各的，
        不会互相挤掉。
        """
        files = sorted(
            directory.glob(f"{stem}.*{suffix}"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[BACKUP_KEEP:]:
            old.unlink(missing_ok=True)

    # ---- 场景列表 / 切换 ----

    def list_scenarios(self) -> list[dict]:
        out = []
        for path in sorted((DATA / "scenarios").glob("*.json")):
            try:
                cfg = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            out.append(
                {
                    "file": path.stem,
                    "id": cfg.get("id", path.stem),
                    "name": cfg.get("name", ""),
                    "map": cfg.get("map", ""),
                    "units": len(cfg.get("units", [])),
                }
            )
        return out

    def use_scenario(self, file_id: str) -> dict:
        path = DATA / "scenarios" / f"{file_id}.json"
        if not path.is_file():
            return {"ok": False, "reason": f"场景 {file_id!r} 不存在"}
        try:
            state = load_scenario(path, DATA)
        except Exception as exc:
            return {"ok": False, "reason": f"场景载入失败：{exc}"}
        self.state = state
        self.scenario_file = file_id
        self.history.clear()
        return {"ok": True, "reason": "", "state": self.snapshot()}

    # ---- 编辑器 ----

    def _terrain_catalog(self) -> list[dict]:
        path = DATA / "terrains.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return raw.get("terrains", [])

    def editor_state(self, map_id: str) -> dict:
        path = DATA / "maps" / f"{map_id}.json"
        if not path.is_file():
            return {"ok": False, "reason": f"地图 {map_id!r} 不存在"}
        board = load_board(path)
        data = board.to_dict()
        terrain = data.get("terrain") or {}
        return {
            "ok": True,
            "map": data,
            "terrain_url": ("/assets/" + terrain["image"]) if terrain.get("image") else None,
            "terrains": self._terrain_catalog(),
            "tags": [
                {
                    "id": td.id,
                    "label": td.label or td.id,
                    "scope": td.scope,
                    "turn_start": [_describe_effect(e, self.book) for e in td.effects_at("turn_start")],
                }
                for td in self.book.defs.values()
                if td.scope in ("cell", "both")
            ],
        }

    def save_map(self, data: dict) -> dict:
        """保存地图：先补邻接、再用 Board 校验，最后才落盘。

        顺序很重要——**让引擎当守门人**。编辑器最容易产出"看着对、引擎读不了"的数据，
        与其事后调试，不如保存时就拒绝。
        """
        map_id = data.get("id", "")
        if not re.fullmatch(r"[0-9a-z_\-]{1,40}", map_id):
            return {"ok": False, "reason": f"地图 id 只能用 a-z 0-9 _ -（收到 {map_id!r}）"}
        cells = data.get("cells") or []
        if not cells:
            return {"ok": False, "reason": "地图里没有格"}

        neighbors = compute_neighbors(cells)
        cleaned = []
        for cell in cells:
            polygon = cell.get("polygon") or []
            if len(polygon) < 3:
                return {"ok": False, "reason": f"格 {cell.get('id')} 的顶点少于 3 个"}
            cx = sum(float(p[0]) for p in polygon) / len(polygon)
            cy = sum(float(p[1]) for p in polygon) / len(polygon)
            cleaned.append(
                {
                    "id": cell["id"],
                    "label": cell.get("label", ""),
                    "terrain_type": cell.get("terrain_type", ""),
                    "tags": list(cell.get("tags") or []),
                    "polygon": [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in polygon],
                    "center": [round(cx, 1), round(cy, 1)],
                    "neighbors": neighbors.get(cell["id"], []),
                }
            )

        payload = {
            "id": map_id,
            "name": data.get("name", map_id),
            "terrain": data.get("terrain"),
            "cells": cleaned,
        }
        try:
            Board.from_dict(payload)   # 校验：重复 id、悬空邻居、多边形退化都会在这里炸
        except Exception as exc:
            return {"ok": False, "reason": f"地图不合法：{exc}"}

        path = DATA / "maps" / f"{map_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = self._backup(path)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "ok": True,
            "reason": "",
            "path": str(path),
            "cells": len(cleaned),
            "backup": backup,
        }

    # ---- 编辑器：场景（单位摆放） ----

    def editor_scenario(self, file_id: str) -> dict:
        path = DATA / "scenarios" / f"{file_id}.json"
        if not path.is_file():
            return {"ok": False, "reason": f"场景 {file_id!r} 不存在"}
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))

        faction_file = cfg.get("factions") or "factions/test_factions.json"
        try:
            factions = load_factions(DATA / faction_file)
        except Exception:
            factions = {}

        templates = []
        for tpl in self.templates.values():
            templates.append(
                {
                    "id": tpl.id,
                    "name": tpl.name or tpl.id,
                    "file": f"units/{tpl.id}.json",
                    "image_url": self._image_url_of(f"../images/{tpl.image.rsplit('/', 1)[-1]}"),
                    "initiative": _round(tpl.initiative),
                    "resist": _round(tpl.resist),
                    "ap_max": _round(tpl.ap_max),
                    "tag_ids": list(tpl.tag_ids),
                    "skill_ids": list(tpl.skill_ids),
                }
            )

        return {
            "ok": True,
            "scenario": cfg,
            "templates": sorted(templates, key=lambda x: x["id"]),
            "factions": [f.to_dict() for f in factions.values()],
            "skills": [
                {"id": s.id, "name": s.name or s.id, "ap_cost": s.ap_cost}
                for s in self.skills.values()
            ],
        }

    def save_scenario(self, data: dict) -> dict:
        sid = data.get("id", "")
        if not re.fullmatch(r"[0-9a-z_\-]{1,40}", sid):
            return {"ok": False, "reason": f"场景 id 只能用 a-z 0-9 _ -（收到 {sid!r}）"}
        try:
            # 用真正的建局逻辑跑一遍：地图不存在、格子不存在、同格两人……都会在这里炸
            build_state(data, DATA)
        except Exception as exc:
            return {"ok": False, "reason": f"场景不合法：{exc}"}

        path = DATA / "scenarios" / f"{sid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = self._backup(path)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "ok": True,
            "reason": "",
            "path": str(path),
            "units": len(data.get("units", [])),
            "backup": backup,
        }

    def _image_url_of(self, rel: str) -> str | None:
        candidate = (DATA / "units" / rel).resolve()
        try:
            candidate.relative_to(DATA.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return "/assets/" + candidate.relative_to(DATA.resolve()).as_posix()

    # ---- 试算 ----

    def preview(self, caster_id: str, skill_id: str, target_cell: str) -> dict:
        """在状态副本上真跑一次技能，返回"会发生什么"。

        关键点：**不复制规则，只复制状态**。真正的 `use_skill` 跑在副本上，
        所以标签修正、判定公式、op 顺序全部和正式施放一模一样，
        不存在"预览说 10、实际打了 8"这种两套逻辑打架的问题。
        """
        skill = self.skills.get(skill_id)
        if skill is None:
            return {"ok": False, "reason": f"没有技能 {skill_id!r}", "lines": []}
        caster = self.state.units.get(caster_id)
        if caster is None:
            return {"ok": False, "reason": "施法者不存在", "lines": []}
        if skill_id not in caster.skill_ids:
            return {
                "ok": False,
                "reason": f"{caster.name or caster.id} 不会 {skill.name or skill_id}",
                "lines": [],
            }

        snapshot = self.state.copy()
        start = len(snapshot.journal)
        try:
            result = actions.use_skill(
                snapshot, caster_id, skill, target_cell, rng=_PreviewRandom(), book=self.book
            )
        except Exception as exc:  # 数据写错之类，别把预览炸成 500
            return {"ok": False, "reason": f"试算失败：{exc}", "lines": []}
        if not result.ok:
            return {"ok": False, "reason": result.reason, "lines": []}

        lines: list[str] = []
        probability = None
        for entry in snapshot.journal.entries[start:]:
            if entry.kind == "check":
                probability = entry.detail.get("probability")
            line = self._preview_line(entry)
            if line:
                lines.append(line)

        after = snapshot.units.get(caster_id)
        return {
            "ok": True,
            "reason": "",
            "lines": lines,
            "probability": probability,
            "ap_after": _round(after.ap) if after else None,
        }

    def _preview_line(self, entry) -> str | None:
        if entry.op == "damage_add":
            type_label = DAMAGE_LABELS.get(entry.detail.get("type"), entry.detail.get("type"))
            return f"{type_label}伤害积累 {entry.before} → {entry.after}"
        if entry.op == "modifier":
            label = _tag_label(entry.detail.get("tag"), self.book)
            return f"标签「{label}」：{entry.before} → {entry.after}"
        if entry.kind == "check":
            rule_id = entry.detail.get("rule")
            rule = CHECK_RULES.get(rule_id)
            p = entry.detail.get("probability")
            label = rule.label if rule else rule_id
            return f"{label}判定：失能概率 {p:.0%}（试算不掷骰）"
        if entry.kind == "action":
            return None
        if entry.before is not None or entry.after is not None:
            return f"{entry.note}：{entry.before} → {entry.after}"
        return entry.note or None

    # ---- 视图 ----

    def _image_url(self, unit) -> str | None:
        if not unit.image:
            return None
        candidate = (DATA / "units" / unit.image).resolve()
        try:
            candidate.relative_to(DATA.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return "/assets/" + candidate.relative_to(DATA.resolve()).as_posix()

    def _tag_view(self, ref) -> dict:
        tag_def = self.book.get(ref.id)
        return {
            "id": ref.id,
            "label": (tag_def.label if tag_def else "") or ref.id,
            "stacks": ref.stacks,
            "duration": ref.duration,
        }

    def unit_view(self, unit) -> dict:
        template = self.templates.get(unit.template_id)
        return {
            "id": unit.id,
            "name": unit.name or unit.id,
            "template_id": unit.template_id,
            "template_name": (template.name if template else "") or unit.template_id,
            "side": unit.side,
            "cell": unit.cell,
            "standing": unit.standing,
            "image_url": self._image_url(unit),
            "ap": _round(unit.ap),
            "ap_max": _round(unit.ap_max.value),
            "resist": _round(unit.resist.value),
            "initiative": _round(unit.initiative.value),
            "move_cost": actions.move_cost(unit, self.book),
            "damage": {t: _round(s.value) for t, s in unit.damage.items() if s.value},
            "tags": [self._tag_view(t) for t in unit.tags.values()],
            "skill_ids": list(unit.skill_ids),
        }

    def snapshot(self) -> dict:
        state = self.state
        board = state.board.to_dict()
        terrain = board.get("terrain") or {}
        if terrain.get("image"):
            board["terrain_url"] = "/assets/" + terrain["image"]
        return {
            "board": board,
            "round_no": state.round_no,
            "active_unit_id": state.active_unit_id,
            "turn_order": list(state.turn_order),
            "factions": [f.to_dict() for f in state.factions.values()],
            "units": [self.unit_view(u) for u in state.units.values()],
            "cell_tags": {
                cid: [self._tag_view(t) for t in tags] for cid, tags in state.cell_tags.items()
            },
            "skills": {
                sid: {
                    "name": s.name,
                    "ap_cost": s.ap_cost,
                    "range": s.range,
                    "target_kinds": s.target_kinds,
                    "target_text": "、".join(
                        TARGET_KIND_LABELS.get(k, k) for k in s.target_kinds
                    ),
                    "tag_ids": s.tag_ids,
                    "tag_text": [
                        (self.book.get(t).label if self.book.get(t) else "") or t
                        for t in s.tag_ids
                    ],
                    "desc": s.desc,
                    "effects": s.effects,
                    "effect_text": [_describe_effect(e, self.book) for e in s.effects],
                }
                for sid, s in self.skills.items()
            },
            "tags": {
                tid: {
                    "id": td.id,
                    "label": td.label or td.id,
                    "stackable": td.stackable,
                    "duration_default": td.duration_default,
                    "priority": td.priority,
                    "scale_by_stacks": td.scale_by_stacks,
                    "move_cost_add": td.move_cost_add,
                    "action_cost_add": td.action_cost_add,
                    "passive_add": dict(td.passive_add),
                    "turn_start": [_describe_effect(e, self.book) for e in td.effects_at("turn_start")],
                    # 会伤人的地块标签（如燃烧地表）在地图上要显眼，纯 buff 类不用
                    "damaging": any(
                        e.get("op") == "damage_add" and float(e.get("amount", 0)) > 0
                        for e in td.effects_at("turn_start")
                    ),
                    "turn_end": [_describe_effect(e, self.book) for e in td.effects_at("turn_end")],
                    "incoming": [
                        _describe_modifier(i, self.book) for i in td.effects_at("on_incoming_skill")
                    ],
                    "reactions": [
                        {
                            "when": _describe_condition(r.get("when"), self.book),
                            "effects": [_describe_effect(e, self.book) for e in r.get("effects", [])],
                        }
                        for r in td.reactions
                    ],
                }
                for tid, td in self.book.defs.items()
            },
            "log": [entry.to_dict() for entry in state.journal],
            "log_text": state.journal.text_lines(),
            "outcome": outcome(state),
            "scenario_id": self.scenario_file,
            "can_undo": self.history.can_undo,
            "can_redo": self.history.can_redo,
            "undo_depth": self.history.depth,
        }


SESSION = Session()


class Handler(BaseHTTPRequestHandler):
    server_version = "BoardGame/0.1"

    # ---- 工具 ----

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"ok": False, "reason": message}, status)

    def _file(self, base: Path, rel: str) -> None:
        rel = unquote(rel)
        target = (base / rel.lstrip("/")).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            return self._error("路径越界", 403)
        if not target.is_file():
            return self._error(f"找不到 {rel}", 404)
        ctype = CONTENT_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype)

    # ---- 路由 ----

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/state":
            with SESSION.lock:
                return self._json(SESSION.snapshot())
        if path == "/api/scenarios":
            with SESSION.lock:
                return self._json({"ok": True, "scenarios": SESSION.list_scenarios(), "current": SESSION.scenario_file})
        if path == "/api/editor/scenario":
            qs = parse_qs(urlparse(self.path).query).get("file") or ["demo"]
            with SESSION.lock:
                return self._json(SESSION.editor_scenario(qs[0]))
        if path == "/api/editor/state":
            map_id = (parse_qs(urlparse(self.path).query).get("map") or ["voronoi_map"])[0]
            with SESSION.lock:
                return self._json(SESSION.editor_state(map_id))
        if path.startswith("/assets/"):
            return self._file(DATA, path[len("/assets/") :])
        if path in ("/", ""):
            path = "/index.html"
        return self._file(WEB, path)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return self._error("请求体不是合法 JSON")

        with SESSION.lock:
            try:
                result = self._dispatch(path, body)
            except Exception as exc:  # 引擎抛出的数据/状态异常
                return self._error(f"{type(exc).__name__}: {exc}", 500)
            if result is not None:
                return result
        return self._error(f"未知接口 {path}", 404)

    def _dispatch(self, path: str, body: dict):
        state = SESSION.state

        # ---- 撤销 / 重做 ----

        if path == "/api/undo":
            prev = SESSION.history.undo(state)
            if prev is None:
                return self._json(
                    {"ok": False, "reason": "没有可撤销的操作", "state": SESSION.snapshot()}
                )
            SESSION.state = prev
            return self._json({"ok": True, "reason": "", "state": SESSION.snapshot()})

        if path == "/api/redo":
            nxt = SESSION.history.redo(state)
            if nxt is None:
                return self._json(
                    {"ok": False, "reason": "没有可重做的操作", "state": SESSION.snapshot()}
                )
            SESSION.state = nxt
            return self._json({"ok": True, "reason": "", "state": SESSION.snapshot()})

        # ---- 会产生改动的操作：先存快照，被拒绝再把快照丢掉 ----

        if path == "/api/reset":
            SESSION.reset()
            return self._json({"ok": True, "reason": "", "state": SESSION.snapshot()})

        if path == "/api/move":
            SESSION.history.record(state)
            res = actions.move(state, body.get("unit_id", ""), body.get("dest", ""), book=SESSION.book)
            if not res.ok:
                SESSION.history.drop_last()
            return self._json({"ok": res.ok, "reason": res.reason, "state": SESSION.snapshot()})

        if path == "/api/skill":
            skill_id = body.get("skill_id", "")
            skill = SESSION.skills.get(skill_id)
            if skill is None:
                return self._json(
                    {"ok": False, "reason": f"没有技能 {skill_id!r}", "state": SESSION.snapshot()}
                )
            owner = state.units.get(body.get("caster_id", ""))
            if owner is not None and skill_id not in owner.skill_ids:
                return self._json(
                    {
                        "ok": False,
                        "reason": f"{owner.name or owner.id} 不会 {skill.name or skill_id}",
                        "state": SESSION.snapshot(),
                    }
                )
            SESSION.history.record(state)
            res = actions.use_skill(
                state,
                body.get("caster_id", ""),
                skill,
                body.get("target_cell", ""),
                book=SESSION.book,
            )
            if not res.ok:
                SESSION.history.drop_last()
            return self._json({"ok": res.ok, "reason": res.reason, "state": SESSION.snapshot()})

        # ---- 预演：前端要画高亮，但规则在 Python 里 ----

        if path == "/api/scenarios":
            with SESSION.lock:
                return self._json({"ok": True, "scenarios": SESSION.list_scenarios(), "current": SESSION.scenario_file})
        if path == "/api/scenario/load":
            return self._json(SESSION.use_scenario(body.get("file", "")))

        if path == "/api/editor/scenario":
            return self._json(SESSION.save_scenario(body.get("scenario") or {}))

        if path == "/api/editor/save":
            return self._json(SESSION.save_map(body.get("map") or {}))

        if path == "/api/preview":
            return self._json(
                SESSION.preview(
                    body.get("caster_id", ""),
                    body.get("skill_id", ""),
                    body.get("target_cell", ""),
                )
            )

        if path == "/api/moves":
            unit_id = body.get("unit_id", "")
            try:
                unit = state.unit(unit_id)
            except KeyError:
                return self._json({"ok": False, "reason": f"角色 {unit_id!r} 不存在", "cells": []})
            if not unit.standing or unit.cell is None or unit.ap < actions.move_cost(unit, SESSION.book):
                return self._json({"ok": True, "reason": "", "cells": []})
            cells = [
                nid
                for nid in state.board.neighbor_ids(unit.cell)
                if state.unit_at(nid) is None
            ]
            return self._json({"ok": True, "reason": "", "cells": cells})

        if path == "/api/targets":
            skill_id = body.get("skill_id", "")
            skill = SESSION.skills.get(skill_id)
            if skill is None:
                return self._json({"ok": False, "reason": f"没有技能 {skill_id!r}", "cells": []})
            owner = state.units.get(body.get("caster_id", ""))
            if owner is None or skill_id not in owner.skill_ids:
                return self._json({"ok": False, "reason": "该角色不会这个技能", "cells": []})
            cells = valid_targets(state, body.get("caster_id", ""), skill, book=SESSION.book)
            return self._json({"ok": True, "reason": "", "cells": cells})

        # ---- 回合推进 ----

        if path == "/api/turn":
            op = body.get("op", "")
            before = SESSION.history.record(state)
            if op == "start_round":
                begin_round(state, rng=random.Random())
                begin_turn(state, SESSION.book)
            elif op == "end_turn":
                nxt = end_turn(state, SESSION.book)
                if nxt is None:
                    end_round(state)
                else:
                    begin_turn(state, SESSION.book)
            else:
                SESSION.history.drop_last()
                return self._json({"ok": False, "reason": f"未知回合操作 {op!r}"}, 400)

            # 状态没变（例如本轮流已结束还在点"结束行动"）就不留撤销点
            if state.to_dict() == before:
                SESSION.history.drop_last()
            return self._json({"ok": True, "reason": "", "state": SESSION.snapshot()})

        return None

    def log_message(self, fmt: str, *args) -> None:  # 少刷屏
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    server = ThreadingHTTPServer((HOST, port), Handler)
    print(f"棋盘战棋 已启动：http://{HOST}:{port}/   （Ctrl+C 停止）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
