"""turn.py 的验收测试，对应 docs/02-tasks.md 的 9 条。

运行：
    cd code/board-game
    python -B -m unittest discover -s tests -t . -v
"""

import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.board import load_board  # noqa: E402
from engine.state import GameState, StateError  # noqa: E402
from engine.turn import (  # noqa: E402
    INITIATIVE_ROLL_MAX,
    begin_round,
    build_order,
    current_unit,
    end_turn,
    finish_round,
    is_round_over,
    order_and_rolls,
    roll_initiative,
)
from engine.unit import Stat, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"

CELLS = ["a", "b", "c", "d", "e", "f"]


class TurnCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.state = GameState(board=self.board)

    def add(self, uid: str, initiative: float, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        unit.initiative = Stat(initiative)
        self.state.place(unit, cell)
        return unit


class TestOrder(TurnCase):
    def test_01_order_by_initiative(self) -> None:
        self.add("slow", 3, "a")
        self.add("fast", 7, "b")
        self.add("mid", 5, "c")
        self.assertEqual(build_order(self.state), ["fast", "mid", "slow"])

    def test_02_tie_keeps_insertion_order(self) -> None:
        self.add("first", 5, "a")
        self.add("second", 5, "b")
        self.assertEqual(build_order(self.state), ["first", "second"])
        # 反过来插入也要保持插入序，证明不是靠 id 排序
        self.state.units.clear()
        self.state.cell_tags.clear()
        self.add("zeta", 5, "a")
        self.add("alpha", 5, "b")
        self.assertEqual(build_order(self.state), ["zeta", "alpha"])

    def test_03_dead_excluded_from_order(self) -> None:
        self.add("ok1", 7, "a")
        self.add("dead", 9, "b")
        self.state.incapacitate("dead")
        self.assertEqual(build_order(self.state), ["ok1"])

    def test_03b_roll_is_within_range_and_sorted(self) -> None:
        self.add("slow", 3, "a")
        self.add("fast", 7, "b")
        order, totals = order_and_rolls(self.state, random.Random(1234))
        self.assertIsNotNone(totals)
        values = [totals[uid] for uid in order]  # type: ignore[index]
        self.assertEqual(values, sorted(values, reverse=True), "必须按掷骰后的总值降序")
        for uid, total in totals.items():  # type: ignore[union-attr]
            init = self.state.units[uid].initiative.value
            self.assertTrue(init <= total <= init + INITIATIVE_ROLL_MAX, "掷骰只在 0–10")

    def test_03c_same_seed_same_order(self) -> None:
        self.add("a", 5, "a")
        self.add("b", 5, "b")
        self.add("c", 5, "c")
        first, _ = order_and_rolls(self.state, random.Random(99))
        second, _ = order_and_rolls(self.state, random.Random(99))
        self.assertEqual(first, second, "同种子必须同顺序")
        self.assertEqual(sorted(first), ["a", "b", "c"], "不能丢人")

    def test_03d_ties_are_rerolled(self) -> None:
        # 四个先攻相同的角色，掷骰后不应出现并列
        for uid in ("a", "b", "c", "d"):
            self.add(uid, 5, {"a": "a", "b": "b", "c": "c", "d": "f"}[uid])
        totals = roll_initiative(self.state, random.Random(7))
        self.assertEqual(len(set(totals.values())), len(totals), f"仍有并列：{totals}")

    def test_03e_no_rng_means_no_roll(self) -> None:
        self.add("slow", 3, "a")
        self.add("fast", 7, "b")
        order, totals = order_and_rolls(self.state)
        self.assertIsNone(totals, "不传 rng 就不掷骰")
        self.assertEqual(order, ["fast", "slow"])


class TestRound(TurnCase):
    def test_04_begin_round_refreshes(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        self.state.units["u1"].ap = 0
        self.state.units["u2"].ap = 1
        begin_round(self.state)
        self.assertEqual(self.state.round_no, 1)
        self.assertEqual(self.state.units["u1"].ap, 5)
        self.assertEqual(self.state.units["u2"].ap, 5)
        self.assertEqual(self.state.turn_order, ["u1", "u2"])
        self.assertEqual(self.state.active_unit_id, "u1")

    def test_04b_begin_round_logs_rolls(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        begin_round(self.state, rng=random.Random(3))
        entry = [e for e in self.state.journal if e.action == "round_start"][0]
        self.assertIn("rolls", entry.detail, "掷骰结果必须写进日志（DEC-09 的同类要求）")
        self.assertEqual(set(entry.detail["rolls"]), {"u1", "u2"})
        self.assertIn("先攻掷骰", entry.note)

    def test_05_advance_through_round(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        begin_round(self.state)
        self.assertEqual(current_unit(self.state).id, "u1")  # type: ignore[union-attr]
        self.assertEqual(end_turn(self.state).id, "u2")  # type: ignore[union-attr]
        self.assertIsNone(end_turn(self.state))
        self.assertIsNone(self.state.active_unit_id)

    def test_06_skip_dead_mid_round(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        self.add("u3", 3, "c")
        begin_round(self.state)
        self.assertEqual(current_unit(self.state).id, "u1")  # type: ignore[union-attr]
        self.state.incapacitate("u2")
        self.assertEqual(end_turn(self.state).id, "u3", "失去战斗能力的 u2 要被跳过")  # type: ignore[union-attr]
        self.assertIsNone(end_turn(self.state))

    def test_07_is_round_over(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        self.assertTrue(is_round_over(self.state), "还没开始新轮，顺序为空即没有可行动者")
        begin_round(self.state)
        self.assertFalse(is_round_over(self.state))
        end_turn(self.state)
        self.assertFalse(is_round_over(self.state))
        end_turn(self.state)
        self.assertTrue(is_round_over(self.state))

    def test_08_begin_round_twice_raises(self) -> None:
        self.add("u1", 7, "a")
        begin_round(self.state)
        with self.assertRaises(StateError):
            begin_round(self.state)

    def test_09_finish_round(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        begin_round(self.state)
        finish_round(self.state)
        self.assertTrue(is_round_over(self.state))
        self.assertIsNone(current_unit(self.state))
        self.assertIsNone(self.state.active_unit_id)
        begin_round(self.state)  # 收尾后能开新轮
        self.assertEqual(self.state.round_no, 2)


class TestPersistence(TurnCase):
    def test_10_round_state_survives_save_load(self) -> None:
        self.add("u1", 7, "a")
        self.add("u2", 5, "b")
        begin_round(self.state)
        end_turn(self.state)
        data = self.state.to_dict()
        back = GameState.from_dict(data)
        self.assertEqual(back.to_dict(), data)
        self.assertEqual(back.turn_order, ["u1", "u2"])
        self.assertEqual(back.turn_index, 1)
        self.assertEqual(back.active_unit_id, "u2")
        self.assertEqual(back.round_no, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
