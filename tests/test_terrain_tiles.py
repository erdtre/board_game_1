"""地图 `cell.tiles` → 地块单位的生成与 patch 分组（板块二第 1 步）。

规则（2026-12-08 定）：
- 地块单位半径 0.5 米；
- **相互重叠**的格算同一片（同 patch，共用一个行动槽），不要求同模板。

跑：
    cd E:\\Games\\board-game
    python -B -m unittest discover -s tests -t . -q
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import turn  # noqa: E402
from engine.board import Board  # noqa: E402
from engine.scenario import _spawn_map_tiles  # noqa: E402
from engine.state import GameState  # noqa: E402

DATA = ROOT / "data"


def board_with(cells: list[dict]) -> Board:
    """构造一张最小地图：每格给个中心和 polygon，够生成地块用了。"""
    raw = {"id": "tmp", "name": "测试图", "cells": []}
    for cell in cells:
        cx, cy = cell["center"]
        raw["cells"].append({
            "id": cell["id"],
            "label": cell["id"],
            "center": [cx, cy],
            "polygon": [[cx - 40, cy - 40], [cx + 40, cy - 40], [cx + 40, cy + 40], [cx - 40, cy + 40]],
            "neighbors": [],
            "tiles": cell.get("tiles", []),
        })
    return Board.from_dict(raw)


class TileCase(unittest.TestCase):
    def build(self, cells: list[dict]) -> GameState:
        board = board_with(cells)
        state = GameState(board=board)
        _spawn_map_tiles(state, DATA, board)
        return state

    def zones(self, state: GameState) -> list:
        return [u for u in state.units.values() if u.kind == "zone"]


class TestSpawn(TileCase):
    def test_01_one_unit_per_tile(self) -> None:
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile"]},
            {"id": "b", "center": [400, 100], "tiles": ["water_tile"]},
        ])

        zones = self.zones(state)
        self.assertEqual(len(zones), 2)
        self.assertEqual({z.template_id for z in zones}, {"rough_tile", "water_tile"})
        for z in zones:
            self.assertEqual(z.kind, "zone")
            self.assertEqual(len(z.auras), 1)
            self.assertAlmostEqual(z.auras[0].radius, 0.5, places=3)

    def test_02_cell_without_tiles_spawns_nothing(self) -> None:
        state = self.build([{"id": "a", "center": [100, 100]}])
        self.assertEqual(self.zones(state), [])

    def test_03_multiple_tiles_in_one_cell(self) -> None:
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile", "flammable_tile"]},
        ])
        self.assertEqual(len(self.zones(state)), 2)


class TestPatchGrouping(TileCase):
    def test_01_overlapping_tiles_share_patch(self) -> None:
        # 相距 0.8 米（< 半径之和 1.0）→ 同一片
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile"]},
            {"id": "b", "center": [180, 100], "tiles": ["flammable_tile"]},
        ])

        patches = {z.patch for z in self.zones(state)}
        self.assertEqual(len(patches), 1, "重叠就该是同一片（不分模板）")

    def test_02_far_tiles_are_separate_patches(self) -> None:
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile"]},
            {"id": "b", "center": [500, 100], "tiles": ["rough_tile"]},
        ])

        patches = {z.patch for z in self.zones(state)}
        self.assertEqual(len(patches), 2)

    def test_03_chain_overlap_merges_into_one_patch(self) -> None:
        # a-b 交叠、b-c 交叠、a-c 不交叠 → 仍然一片（并查集传递）
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile"]},
            {"id": "b", "center": [180, 100], "tiles": ["water_tile"]},
            {"id": "c", "center": [260, 100], "tiles": ["snow_tile"]},
        ])

        patches = {z.patch for z in self.zones(state)}
        self.assertEqual(len(patches), 1)

    def test_04_one_patch_takes_one_turn_slot(self) -> None:
        state = self.build([
            {"id": "a", "center": [100, 100], "tiles": ["rough_tile"]},
            {"id": "b", "center": [180, 100], "tiles": ["water_tile"]},
        ])
        turn.begin_round(state)

        self.assertEqual(len(state.turn_order), 2, "两片地块共用一个行动槽")
        turn.end_turn(state)
        self.assertIsNone(turn.current_unit(state), "整片结算完就该轮到下一位")


if __name__ == "__main__":
    unittest.main()
