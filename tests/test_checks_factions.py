"""checks.py + factions.py + stat_set / 溃逃 的验收测试（P6，22 条）。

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

from engine import actions  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.checks import RULES, death_probability  # noqa: E402
from engine.effects import EffectError  # noqa: E402
from engine.factions import (  # noqa: E402
    Faction,
    standing_sides,
    load_factions,
    outcome,
    participants,
)
from engine.skill import Skill  # noqa: E402
from engine.state import GameState, StateError  # noqa: E402
from engine.unit import Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
FACTION_FILE = ROOT / "data" / "factions" / "test_factions.json"


def check_skill(rule_id: str, effects=None, ap_cost: int = 0) -> Skill:
    return Skill(
        id=f"check_{rule_id}",
        name="判定",
        ap_cost=ap_cost,
        target_kinds=["other"],
        range=1,
        effects=effects if effects is not None else [{"op": "death_check", "rule": rule_id}],
    )


class CheckCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.add("u1", "a", "red")
        self.add("e1", "b", "blue")

    def add(self, uid: str, cell: str, side: str) -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def checks(self):
        return [e for e in self.state.journal if e.kind == "check"]


class TestProbability(unittest.TestCase):
    def test_01_boundaries(self) -> None:
        self.assertEqual(death_probability(0, 0), 0.0)
        self.assertEqual(death_probability(100, 0), 1.0)
        self.assertAlmostEqual(
            death_probability(100, 100), 0.25, places=6, msg="每 50 抗性减半，不是免疫"
        )
        self.assertEqual(death_probability(1000, 0), 1.0, "超高伤害要截断到 1")
        self.assertAlmostEqual(death_probability(100, 50), 0.5)
        self.assertAlmostEqual(death_probability(50, 20), 0.5 * 2**-0.4, places=6)
        self.assertAlmostEqual(
            death_probability(100, 200), 0.0625, places=6, msg="抗性没有上限，200 仍有效"
        )

    def test_02_never_zero_for_any_resist(self) -> None:
        self.assertGreater(death_probability(100, 400), 0.0, "抗性再高也不是硬零")
        self.assertGreaterEqual(death_probability(1, 300), 0.0)

    def test_02_rules_registered(self) -> None:
        self.assertEqual(sorted(RULES), ["execution", "mind_shatter", "rout"])


class TestDeathCheck(CheckCase):
    def test_03_execution_certain(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 100)
        e1.resist.set_base(0)
        result = actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(1))
        self.assertTrue(result, result.reason)
        self.assertFalse(e1.standing, "p=1 时必须失能")
        self.assertIsNone(e1.cell)

    def test_04_execution_uses_all_types(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 60)
        e1.add_damage("poison", 40)
        e1.resist.set_base(0)
        actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(7))
        self.assertFalse(e1.standing, "60+40=100，处决看全部类型之和")
        entry = self.checks()[0]
        self.assertEqual(entry.detail["damage"], 100)

    def test_05_mind_shatter_ignores_other_types(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 100)
        e1.resist.set_base(0)
        actions.use_skill(self.state, "u1", check_skill("mind_shatter"), "b", rng=random.Random(3))
        self.assertTrue(e1.standing, "心灵伤害为 0，不该失能")
        entry = self.checks()[0]
        self.assertEqual(entry.detail["damage"], 0)
        self.assertEqual(entry.detail["probability"], 0.0)

    def test_06_check_log_fields(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 50)
        e1.resist.set_base(20)
        actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(5))
        entry = self.checks()[0]
        self.assertEqual(entry.detail["rule"], "execution")
        self.assertEqual(entry.detail["damage"], 50)
        self.assertEqual(entry.detail["resist"], 20)
        self.assertAlmostEqual(entry.detail["probability"], 0.5 * 2**-0.4, places=4)
        self.assertIn("roll", entry.detail)
        self.assertIn("incapacitated", entry.detail)
        self.assertIn("失能概率 38%", entry.note)

    def test_07_incapacitated_side_effects(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 100)
        e1.resist.set_base(0)
        actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(2))
        self.assertIsNone(self.state.unit_at("b"))
        self.state.validate()
        ops = [entry.op for entry in self.state.journal]
        self.assertIn("incapacitate", ops)

    def test_08_remaining_ops_skipped_after_incapacitation(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 100)
        e1.resist.set_base(0)
        skill = check_skill(
            "execution",
            effects=[
                {"op": "death_check", "rule": "execution"},
                {"op": "damage_add", "type": "fire", "amount": 5},
            ],
        )
        actions.use_skill(self.state, "u1", skill, "b", rng=random.Random(4))
        self.assertEqual(e1.damage_of("fire"), 0, "失能后不再受伤")
        notes = [entry.note for entry in self.state.journal if "跳过" in entry.note]
        self.assertEqual(len(notes), 1)
        self.assertIn("已失去战斗能力", notes[0])

    def test_09_no_death_when_probability_zero(self) -> None:
        e1 = self.state.units["e1"]
        actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(0))
        self.assertTrue(e1.standing)
        self.assertNotIn("incapacitate", [entry.op for entry in self.state.journal])

    def test_10_same_seed_same_result(self) -> None:
        e1 = self.state.units["e1"]
        e1.add_damage("physical", 50)
        e1.resist.set_base(20)
        actions.use_skill(self.state, "u1", check_skill("execution"), "b", rng=random.Random(42))
        first = self.checks()[0].detail["roll"]
        state2 = GameState(board=self.board)
        state2.round_no = 1
        state2.place(Unit.from_template(self.tpl, "u1", side="red", cell="a"), "a")
        e2 = Unit.from_template(self.tpl, "e1", side="blue", cell="b")
        state2.place(e2, "b")
        e2.add_damage("physical", 50)
        e2.resist.set_base(20)
        actions.use_skill(state2, "u1", check_skill("execution"), "b", rng=random.Random(42))
        second = [e for e in state2.journal if e.kind == "check"][0].detail["roll"]
        self.assertEqual(first, second, "同种子必须同结果")


class TestStatSet(CheckCase):
    def test_11_stat_set_writes_base(self) -> None:
        e1 = self.state.units["e1"]
        skill = check_skill("execution", effects=[{"op": "stat_set", "stat": "resist", "value": 0}])
        actions.use_skill(self.state, "u1", skill, "b")
        self.assertEqual(e1.resist.value, 0)
        entry = [e for e in self.state.journal if e.op == "stat_set"][-1]
        self.assertEqual(entry.before, 50)
        self.assertEqual(entry.after, 0)

    def test_12_stat_set_then_add_starts_from_zero(self) -> None:
        e1 = self.state.units["e1"]
        skill = check_skill(
            "execution",
            effects=[
                {"op": "stat_set", "stat": "resist", "value": 0},
                {"op": "resist_add", "amount": 10},
            ],
        )
        actions.use_skill(self.state, "u1", skill, "b")
        self.assertEqual(e1.resist.value, 10)

    def test_13_stat_set_rejects_unsupported_stat(self) -> None:
        skill = check_skill("execution", effects=[{"op": "stat_set", "stat": "ap", "value": 0}])
        with self.assertRaises(EffectError):
            actions.use_skill(self.state, "u1", skill, "b")


class TestFlee(CheckCase):
    def test_14_flee_always_incapacitates(self) -> None:
        for seed in (0, 15, 42, 99):
            with self.subTest(seed=seed):
                state = GameState(board=self.board)
                state.round_no = 1
                unit = Unit.from_template(self.tpl, "u1", side="red", cell="a")
                state.place(unit, "a")
                skill = Skill.from_json(ROOT / "data" / "skills" / "flee.json")
                result = actions.use_skill(state, "u1", skill, "a", rng=random.Random(seed))
                self.assertTrue(result, result.reason)
                self.assertFalse(unit.standing, "溃逃必须必定离场")
                self.assertIsNone(unit.cell)
                ops = [entry.op for entry in state.journal]
                self.assertIn("resist_add", ops)
                self.assertIn("death_check", ops)
                self.assertIn("incapacitate", ops)

    def test_15_flee_logs_resist_zeroing(self) -> None:
        unit = self.state.units["u1"]
        skill = Skill.from_json(ROOT / "data" / "skills" / "flee.json")
        actions.use_skill(self.state, "u1", skill, "a", rng=random.Random(11))
        entry = [e for e in self.state.journal if e.op == "resist_add"][0]
        self.assertEqual(entry.before, 50)
        self.assertEqual(entry.after, 0)
        self.assertFalse(unit.standing)


class FactionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.factions = load_factions(FACTION_FILE)
        self.state = GameState(board=self.board, factions=self.factions)
        self.state.round_no = 1

    def add(self, uid: str, cell: str, side: str) -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit


class TestFactions(FactionCase):
    def test_16_load_factions(self) -> None:
        self.assertEqual(sorted(self.factions), ["blue", "green", "red"])
        self.assertEqual(self.factions["red"].name, "赤军")

    def test_17_red_gone_is_loss_even_with_three_way(self) -> None:
        # 2026-12-08 改的规则：红方全灭就算输，不再等绿蓝打完
        self.add("r1", "a", "red")
        self.add("b1", "b", "blue")
        self.add("g1", "c", "green")
        self.assertIsNone(outcome(self.state))
        self.state.incapacitate("r1")
        self.assertEqual(outcome(self.state), "lose")

    def test_18_enemies_gone_is_win(self) -> None:
        self.add("r1", "a", "red")
        self.add("b1", "b", "blue")
        self.state.incapacitate("b1")
        self.assertEqual(outcome(self.state), "win")

    def test_19_win_needs_all_other_sides_gone(self) -> None:
        self.add("r1", "a", "red")
        self.add("b1", "b", "blue")
        self.add("g1", "c", "green")
        self.state.incapacitate("b1")
        self.assertIsNone(outcome(self.state), "绿方还活着，不算赢")
        self.state.incapacitate("g1")
        self.assertEqual(outcome(self.state), "win")

    def test_20_single_faction_never_wins(self) -> None:
        only_one = {"red": Faction(id="red", name="赤军")}
        state = GameState(board=self.board, factions=only_one)
        state.place(Unit.from_template(self.tpl, "r1", side="red", cell="a"), "a")
        self.assertIsNone(outcome(state), "单方场景不该一开局就获胜")

    def test_21_fallback_without_faction_table(self) -> None:
        state = GameState(board=self.board)
        state.place(Unit.from_template(self.tpl, "r1", side="red", cell="a"), "a")
        state.place(Unit.from_template(self.tpl, "b1", side="blue", cell="b"), "b")
        self.assertIsNone(outcome(state))
        state.incapacitate("b1")
        self.assertEqual(outcome(state), "win")

    def test_21b_no_player_side_in_scenario(self) -> None:
        # 红方根本没上场的图（沙盒/纯 AI 对战）不判胜负
        state = GameState(board=self.board)
        state.place(Unit.from_template(self.tpl, "b1", side="blue", cell="b"), "b")
        state.place(Unit.from_template(self.tpl, "g1", side="green", cell="c"), "c")
        self.assertIsNone(outcome(state))
        state.incapacitate("g1")
        self.assertIsNone(outcome(state), "没有红方就没有「玩家输赢」可言")

    def test_22_unknown_side_rejected(self) -> None:
        unit = Unit.from_template(self.tpl, "x1", side="village", cell="a")
        self.state.place(unit, "a")
        with self.assertRaises(StateError):
            self.state.validate()

    def test_23_participants_include_unplaced(self) -> None:
        self.add("r1", "a", "red")
        self.assertEqual(participants(self.state), {"red", "blue", "green"})
        self.assertEqual(standing_sides(self.state), {"red": 1})

    def test_24_factions_survive_save_load(self) -> None:
        self.add("r1", "a", "red")
        data = self.state.to_dict()
        back = GameState.from_dict(data)
        self.assertEqual(back.to_dict(), data)
        self.assertEqual(sorted(back.factions), ["blue", "green", "red"])

    def test_25_flee_means_loss(self) -> None:
        self.add("r1", "a", "red")
        self.add("b1", "b", "blue")
        skill = Skill.from_json(ROOT / "data" / "skills" / "flee.json")
        actions.use_skill(self.state, "r1", skill, "a", rng=random.Random(6))
        self.assertEqual(outcome(self.state), "lose", "红方溃逃离场 = 全灭")


if __name__ == "__main__":
    unittest.main(verbosity=2)
