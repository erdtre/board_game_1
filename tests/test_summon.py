"""`summon` / `despawn`（运行时增删单位）的验收测试。

对应 HANDOFF §7.6 第 7 项；也是下一步"地块标签改成区域单位"的前置能力。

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

from engine import actions, summon, turn  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.effects import EffectError  # noqa: E402
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Unit, load_template, load_templates  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_DIR = ROOT / "data" / "units"
TPL_FILE = TPL_DIR / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"


class SummonCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.templates = load_templates(TPL_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def ops(self) -> list[str]:
        return [e.op for e in self.state.journal]


class TestSpawn(SummonCase):
    def test_01_spawns_unit_on_board(self) -> None:
        unit = summon.spawn(
            self.state, self.tpl, "c", side="blue", uid="s1"
        )
        self.assertIn("s1", self.state.units)
        self.assertTrue(unit.standing)
        self.assertEqual(unit.cell, "c")
        self.assertEqual(unit.pos, (0.5, 1.0))   # 格心
        self.assertAlmostEqual(unit.ap, unit.ap_max.value, places=3)

    def test_02_spawn_logs(self) -> None:
        summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")
        self.assertIn("summon", self.ops())

    def test_03_spawn_does_not_join_turn_order(self) -> None:
        self.state.turn_order = ["u1"]
        self.state.turn_index = 0
        summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")
        self.assertEqual(self.state.turn_order, ["u1"], "召唤物本轮不插队")

    def test_04_rejects_too_close(self) -> None:
        # c 的格心离 a 的格心 1.0 米，但如果有人站在 c 上就挤了
        self.add("u2", "c", "blue")
        with self.assertRaises(summon.SummonError):
            summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")

    def test_05_ignore_lets_it_spawn_at_caster(self) -> None:
        unit = summon.spawn(
            self.state, self.tpl, "a", side="red", uid="s1", ignore=(self.u1,)
        )
        self.assertIn("s1", self.state.units)
        self.assertEqual(unit.cell, "a")

    def test_06_rejects_unknown_cell(self) -> None:
        with self.assertRaises(summon.SummonError):
            summon.spawn(self.state, self.tpl, "zz", side="blue", uid="s1")

    def test_07_next_uid_is_unique(self) -> None:
        uid1 = summon.next_uid(self.state)
        summon.spawn(self.state, self.tpl, "c", side="blue", uid=uid1)
        uid2 = summon.next_uid(self.state)
        self.assertNotEqual(uid1, uid2)


class TestDespawn(SummonCase):
    def test_01_removes_from_units(self) -> None:
        s1 = summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")
        summon.despawn(self.state, "s1")
        self.assertNotIn("s1", self.state.units)
        self.assertFalse(s1.standing)
        self.assertIn("despawn", self.ops())

    def test_02_cleans_turn_order_and_index(self) -> None:
        self.add("u2", "b", "blue")
        summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")
        self.state.turn_order = ["u1", "s1", "u2"]
        self.state.turn_index = 2          # 已经轮到 u2 了
        summon.despawn(self.state, "s1")
        self.assertEqual(self.state.turn_order, ["u1", "u2"])
        self.assertEqual(self.state.turn_index, 1, "删掉前面的人，索引要往前挪")

    def test_03_clears_active_pointers(self) -> None:
        s1 = summon.spawn(self.state, self.tpl, "c", side="blue", uid="s1")
        self.state.active_unit_id = "s1"
        self.state.turn_started_for = "s1"
        summon.despawn(self.state, "s1")
        self.assertIsNone(self.state.active_unit_id)
        self.assertIsNone(self.state.turn_started_for)

    def test_04_missing_unit_raises(self) -> None:
        with self.assertRaises(KeyError):
            summon.despawn(self.state, "nobody")


class TestSummonSkill(SummonCase):
    def test_01_raise_dead_creates_skeleton(self) -> None:
        skill = self.skills["raise_dead"]
        before = len(self.state.units)

        result = actions.use_skill(
            self.state, "u1", skill, "a", book=None, templates=self.templates
        )

        self.assertTrue(result, result.reason)
        self.assertEqual(len(self.state.units), before + 1)
        new = next(u for uid, u in self.state.units.items() if uid.startswith("summon"))
        self.assertEqual(new.side, "red", "side=caster：跟施法者同阵营")
        self.assertAlmostEqual(self.u1.ap, 2, places=3, msg="亡者复生 3AP")

    def test_02_missing_templates_is_explicit(self) -> None:
        skill = self.skills["raise_dead"]
        with self.assertRaises(EffectError):
            actions.use_skill(self.state, "u1", skill, "a")

    def test_03_occupied_spot_fails_loudly(self) -> None:
        self.add("u2", "b", "blue")
        # 目标 b 上有 u2：落点离 u2 只有 0 米
        skill = Skill.from_dict(
            {
                "id": "bad_summon",
                "name": "坏召唤",
                "ap_cost": 1,
                "target_kinds": ["other"],
                "range": 1,
                "effects": [
                    {"op": "summon", "template": "skeleton", "at": "target_cell"}
                ],
            }
        )
        with self.assertRaises(summon.SummonError):
            actions.use_skill(
                self.state, "u1", skill, "b", templates=self.templates
            )

    def test_04_despawn_op_removes_target(self) -> None:
        self.add("u2", "b", "blue")
        skill = Skill.from_dict(
            {
                "id": "banish",
                "name": "放逐",
                "ap_cost": 1,
                "target_kinds": ["other"],
                "range": 1,
                "effects": [{"op": "despawn", "target": "target"}],
            }
        )

        result = actions.use_skill(self.state, "u1", skill, "b")

        self.assertTrue(result, result.reason)
        self.assertNotIn("u2", self.state.units)

    def test_05_summoned_unit_acts_next_round(self) -> None:
        result = actions.use_skill(
            self.state, "u1", self.skills["raise_dead"], "a", templates=self.templates
        )
        self.assertTrue(result, result.reason)
        new_id = next(uid for uid in self.state.units if uid.startswith("summon"))

        turn.begin_round(self.state, book=None)

        self.assertIn(new_id, self.state.turn_order)


if __name__ == "__main__":
    unittest.main()

class TestInsertAfterSummoner(SummonCase):
    """2026-12-08 定：召唤物插到召唤者后面，本回合接着行动。"""

    def test_01_inserted_right_after_caster(self) -> None:
        ally = self.add("u2", "c", "red")
        self.state.turn_order = ["u1", "u2"]
        self.state.turn_index = 0

        result = actions.use_skill(
            self.state, "u1", self.skills["raise_dead"], "a", templates=self.templates
        )

        self.assertTrue(result, result.reason)
        new_id = next(uid for uid in self.state.units if uid.startswith("summon"))
        self.assertEqual(self.state.turn_order, ["u1", new_id, "u2"])

        turn.end_turn(self.state)          # 结束 u1 的回合
        self.assertEqual(turn.current_unit(self.state).id, new_id, "紧接着就该它动")

    def test_02_caster_already_acted_keeps_current(self) -> None:
        ally = self.add("u2", "c", "red")
        self.state.turn_order = ["u1", "u2"]
        self.state.turn_index = 1          # 已经轮到 u2，u1 行动过了

        actions.use_skill(
            self.state, "u1", self.skills["raise_dead"], "a", templates=self.templates
        )

        self.assertEqual(turn.current_unit(self.state).id, "u2", "当前行动者不能变")
        self.assertEqual(self.state.turn_order[1].startswith("summon"), True)

    def test_03_terrain_summon_does_not_insert(self) -> None:
        self.state.turn_order = ["u1"]
        self.state.turn_index = 0

        zone_tpl = self.templates["mud_field"]
        summon.spawn(
            self.state, zone_tpl, "c", side="neutral", after=self.u1
        )

        self.assertEqual(self.state.turn_order, ["u1"], "地块召唤物下一轮才排")
