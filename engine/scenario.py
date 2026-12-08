"""场景：地图 + 派系 + 棋子摆位，一次性生成初始 GameState。

为什么单独一层
--------------
`load_board` / `load_factions` / `load_template` 各自只管一类数据，
但"这一局怎么摆"是场景的职责。把它抽出来，服务器、测试、以后的编辑器
都能用同一份场景文件起局，不用各写一遍布置代码。

场景文件形状
------------
```json
{
  "id": "demo",
  "map": "maps/test_map.json",
  "factions": "factions/test_factions.json",
  "units": [
    {"template": "units/skeleton.json", "id": "r1", "name": "赤军骷髅",
     "side": "red", "cell": "a", "skill_ids": ["execution_strike", "flee"]}
  ]
}
```
所有路径都相对于 `data_dir`。`skill_ids` 省略时用模板自带的技能。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .board import load_board
from .geometry import PIXELS_PER_METER
from .factions import load_factions
from .state import GameState
from .unit import TagRef, Unit, load_template

__all__ = ["ScenarioError", "load_scenario", "build_state"]


class ScenarioError(ValueError):
    """场景文件非法。"""


def load_scenario(path: str | Path, data_dir: str | Path | None = None) -> GameState:
    p = Path(path)
    if not p.is_file():
        raise ScenarioError(f"场景文件不存在: {p}")
    root = Path(data_dir) if data_dir is not None else p.parent

    try:
        cfg: dict[str, Any] = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ScenarioError(f"场景文件不是合法 JSON: {p}（{exc}）") from None

    return build_state(cfg, root)


def build_state(cfg: dict[str, Any], root: str | Path) -> GameState:
    """按场景字典建一局。

    单独抽出来，是为了让**编辑器的保存校验**能复用同一套建局逻辑：
    保存前先用它跑一遍，跑不通就拒绝落盘。
    """
    root = Path(root)
    if "map" not in cfg:
        raise ScenarioError("场景缺少 map")
    board = load_board(root / cfg["map"])

    factions = {}
    if cfg.get("factions"):
        factions = load_factions(root / cfg["factions"])

    state = GameState(board=board, factions=factions)

    # 地图上写的"地块固有标签"（旧写法，泥泞、激流…）灌进状态。
    # 2026-12-08 起新地图改用 `cell.tiles`（地块单位），这里只为兼容老图保留。
    for cell in board:
        for tag_id in cell.tags:
            state.add_cell_tag(cell.id, TagRef(id=tag_id))

    seen: set[str] = set()
    for i, spec in enumerate(cfg.get("units", [])):
        for key in ("template", "id", "cell"):
            if key not in spec:
                raise ScenarioError(f"第 {i} 个棋子缺少 {key!r}")
        if spec["id"] in seen:
            raise ScenarioError(f"棋子 id 重复: {spec['id']!r}")
        seen.add(spec["id"])
        tpl = load_template(root / spec["template"])
        unit = Unit.from_template(
            tpl,
            spec["id"],
            name=spec.get("name"),
            side=spec.get("side", "neutral"),
            cell=None,
        )
        if spec.get("image"):
            unit.image = spec["image"]
        if spec.get("skill_ids"):
            unit.skill_ids = list(spec["skill_ids"])
        # 一片地可以由多个小地块单位拼成，它们共用一个 `patch`（也就共用一个行动槽）
        if spec.get("patch"):
            unit.patch = str(spec["patch"])
        state.place(unit, spec["cell"])
        # 连续位置：场景里写了 pos 就用它，否则用格子中心（米）
        if spec.get("pos"):
            unit.pos = (float(spec["pos"][0]), float(spec["pos"][1]))
        else:
            center = board.cell(unit.cell).center
            unit.pos = (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)

    _spawn_map_tiles(state, root, board)
    return state


def _spawn_map_tiles(state: GameState, root: Path, board) -> None:
    """把地图 `cell.tiles` 里写的模板变成**地块单位**。

    规则（2026-12-08 定）：
    - 半径统一 0.5 米（模板里写）；
    - **相互重叠的格算同一片**（不分模板），共用一个 `patch`（= 一个行动槽）。

    地块不挡路、不占位，所以不经过 `state.place()` 的"一格一人"检查，直接写进 units。
    """
    entries: list[tuple[str, object, float]] = []      # (格 id, 模板, 半径米)
    cache: dict[str, object] = {}
    for cell in board:
        for template_id in getattr(cell, "tiles", []) or []:
            tpl = cache.get(template_id)
            if tpl is None:
                tpl = load_template(root / "units" / f"{template_id}.json")
                cache[template_id] = tpl
            radius = max((a.radius for a in getattr(tpl, "auras", [])), default=0.5)
            entries.append((cell.id, tpl, radius))

    if not entries:
        return

    def center_m(cell_id: str) -> tuple[float, float]:
        center = board.cell(cell_id).center
        return (center[0] / PIXELS_PER_METER, center[1] / PIXELS_PER_METER)

    # 并查集：同模板且圆盘相交的格归到一片
    parent = list(range(len(entries)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    # 只要两片地块的圆盘相交就算一片（**不要求同模板**，用户 2026-12-08 定）。
    # 一整片"泥+水+火"共用一个行动槽，轮到它时各成员的 aura 依次生效。
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            gap = math.dist(center_m(entries[i][0]), center_m(entries[j][0]))
            if gap <= entries[i][2] + entries[j][2] + 1e-9:
                union(i, j)

    for idx, (cell_id, tpl, _radius) in enumerate(entries):
        unit = Unit.from_template(tpl, f"{tpl.id}@{cell_id}", side="neutral", cell=None)
        unit.cell = cell_id
        unit.pos = center_m(cell_id)
        unit.patch = f"patch#{find(idx)}"
        state.units[unit.id] = unit

    state.validate()
