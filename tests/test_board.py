"""board.py 的验收测试，对应 docs/02-tasks.md 第 4 节的 16 条。

为什么用标准库 unittest 而不是 pytest：
当前工程一个第三方包都没装（装包需要你批准），测试本身不该依赖待批准的安装。
unittest 是内置的，直接能跑；以后装了 pytest 也能跑这个文件（pytest 兼容 unittest 类）。

运行：
    cd code/board-game
    python -B -m unittest discover -s tests -t . -v
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.board import Board, BoardError, load_board  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"


class TestTestMap(unittest.TestCase):
    """基于 data/maps/test_map.json 的 6 格地图。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.board = load_board(MAP_FILE)

    def test_01_size(self) -> None:
        self.assertEqual(len(self.board), 6)
        self.assertEqual(
            set(self.board.cells),
            {"a", "b", "c", "d", "e", "f"},
        )

    def test_02_distance_to_self(self) -> None:
        self.assertEqual(self.board.distance("a", "a"), 0)

    def test_03_adjacent(self) -> None:
        self.assertEqual(self.board.distance("a", "b"), 1)
        self.assertTrue(self.board.is_adjacent("a", "b"))
        self.assertTrue(self.board.is_adjacent("b", "a"), "邻接必须对称")

    def test_04_two_steps(self) -> None:
        self.assertEqual(self.board.distance("a", "d"), 2)

    def test_05_three_steps(self) -> None:
        self.assertEqual(self.board.distance("a", "e"), 3)

    def test_06_four_steps(self) -> None:
        self.assertEqual(self.board.distance("a", "f"), 4)

    def test_07_cross_map(self) -> None:
        self.assertEqual(self.board.distance("c", "f"), 3)
        self.assertEqual(self.board.distance("f", "a"), 4, "距离必须对称")

    def test_08_cells_within(self) -> None:
        self.assertEqual(self.board.cells_within("a", 1), {"a": 0, "b": 1, "c": 1})
        self.assertEqual(
            self.board.cells_within("a", 2),
            {"a": 0, "b": 1, "c": 1, "d": 2},
        )
        self.assertEqual(self.board.cells_within("a", -1), {})

    def test_09_unknown_cell(self) -> None:
        with self.assertRaises(KeyError):
            self.board.cell("zzz")
        with self.assertRaises(KeyError):
            self.board.distance("a", "zzz")

    def test_10_neighbor_completion(self) -> None:
        """JSON 只写一侧，载入后两侧都要有。"""
        data = {
            "id": "m",
            "cells": [
                {"id": "x", "polygon": [[0, 0], [10, 0], [10, 10]], "neighbors": ["y"]},
                {"id": "y", "polygon": [[20, 0], [30, 0], [30, 10]], "neighbors": []},
            ],
        }
        board = Board.from_dict(data)
        self.assertIn("x", board.cell("y").neighbors)
        self.assertIn("y", board.cell("x").neighbors)
        self.assertEqual(board.distance("x", "y"), 1)
        self.assertEqual(board.distance("y", "x"), 1)

    def test_11_dangling_neighbor(self) -> None:
        data = {
            "id": "m",
            "cells": [{"id": "x", "polygon": [[0, 0], [1, 0], [1, 1]], "neighbors": ["nope"]}],
        }
        with self.assertRaises(BoardError) as ctx:
            Board.from_dict(data)
        self.assertIn("nope", str(ctx.exception))

    def test_12_duplicate_id(self) -> None:
        data = {
            "id": "m",
            "cells": [
                {"id": "x", "polygon": [[0, 0], [1, 0], [1, 1]]},
                {"id": "x", "polygon": [[2, 0], [3, 0], [3, 1]]},
            ],
        }
        with self.assertRaises(BoardError):
            Board.from_dict(data)

    def test_13_bad_polygon(self) -> None:
        data = {"id": "m", "cells": [{"id": "x", "polygon": [[0, 0], [1, 1]]}]}
        with self.assertRaises(BoardError):
            Board.from_dict(data)

    def test_14_self_loop(self) -> None:
        data = {"id": "m", "cells": [{"id": "x", "polygon": [[0, 0], [1, 0], [1, 1]], "neighbors": ["x"]}]}
        with self.assertRaises(BoardError):
            Board.from_dict(data)

    def test_15_round_trip(self) -> None:
        once = self.board.to_dict()
        again = Board.from_dict(once).to_dict()
        self.assertEqual(once, again)

    def test_16_center_from_polygon(self) -> None:
        data = {
            "id": "m",
            "cells": [{"id": "x", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]], "neighbors": []}],
        }
        cell = Board.from_dict(data).cell("x")
        self.assertEqual(cell.center, (5.0, 5.0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
