"""skill.py 的验收测试（P4-a，11 条）。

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

from engine.board import load_board  # noqa: E402
from engine.skill import (  # noqa: E402
    Skill,
    SkillError,
    check_target,
    load_skill,
    load_skills,
    target_kind,
    valid_targets,
)
from engine.state import GameState  # noqa: E402
from engine.unit import Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"


class SkillCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.strike = self.skills["execution_strike"]
        self.mend = self.skills["self_mend"]
        self.state = GameState(board=self.board)

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit


class TestLoading(SkillCase):
    def test_01_load_skills(self) -> None:
        # 只断言"包含"，不写死全集——数据目录会持续增加技能
        self.assertTrue(
            {"execution_strike", "self_mend", "flame_bolt"} <= set(self.skills),
            f"缺少基础技能：{sorted(self.skills)}",
        )
        self.assertEqual(self.strike.name, "断魂一击")
        self.assertEqual(self.strike.ap_cost, 2)
        self.assertEqual(self.strike.range, 1)
        self.assertEqual(self.strike.target_kinds, ["other"])
        self.assertEqual(len(self.strike.effects), 2)
        self.assertEqual(self.strike.effects[0]["op"], "damage_add")
        self.assertEqual(self.mend.target_kinds, ["self"])
        self.assertEqual(self.mend.range, 0)

    def test_02_bad_data_rejected(self) -> None:
        with self.assertRaises(SkillError):
            Skill(id="x", ap_cost=-1)
        with self.assertRaises(SkillError):
            Skill(id="x", target_kinds=["allies"])
        with self.assertRaises(SkillError):
            Skill(id="x", target_kinds=[])
        with self.assertRaises(SkillError):
            Skill(id="x", range=-1)
        with self.assertRaises(SkillError):
            Skill(id="x", effects=[{"type": "damage_add"}])
        with self.assertRaises(SkillError):
            Skill(id="x", target_kinds=["self", "self"])

    def test_03_single_file_load(self) -> None:
        one = load_skill(SKILL_DIR / "execution_strike.json")
        self.assertEqual(one.id, "execution_strike")
        self.assertEqual(one.to_dict(), self.strike.to_dict())


class TestTargeting(SkillCase):
    def test_04_adjacent_enemy_ok(self) -> None:
        self.add("u1", "a")
        self.add("e1", "b", side="blue")
        check = check_target(self.state, "u1", self.strike, "b")
        self.assertTrue(check, check.reason)
        self.assertEqual(check.reason, "")

    def test_05_out_of_range(self) -> None:
        self.add("u1", "a")
        self.add("e1", "d", side="blue")  # a -> d 两步
        check = check_target(self.state, "u1", self.strike, "d")
        self.assertFalse(check)
        self.assertIn("超出射程", check.reason)

    def test_06_not_enough_ap(self) -> None:
        self.add("u1", "a")
        self.add("e1", "b", side="blue")
        self.state.units["u1"].ap = 1
        check = check_target(self.state, "u1", self.strike, "b")
        self.assertFalse(check)
        self.assertIn("行动力不足", check.reason)

    def test_07_cannot_target_self(self) -> None:
        self.add("u1", "a")
        check = check_target(self.state, "u1", self.strike, "a")
        self.assertFalse(check)
        self.assertIn("目标类型不符", check.reason)

    def test_08_self_only_skill(self) -> None:
        self.add("u1", "a")
        self.add("e1", "b", side="blue")
        self.assertTrue(check_target(self.state, "u1", self.mend, "a"))
        other = check_target(self.state, "u1", self.mend, "b")
        self.assertFalse(other)
        self.assertIn("目标类型不符", other.reason)
        self.assertEqual(valid_targets(self.state, "u1", self.mend), ["a"])

    def test_09_empty_cell_needs_adjacent(self) -> None:
        self.add("u1", "a")
        ground = Skill(
            id="fire_field",
            name="火海",
            ap_cost=1,
            target_kinds=["empty"],
            range=3,
            effects=[{"op": "cell_tag_add", "selector": "target_cell", "tag": "flame_field"}],
        )
        near = check_target(self.state, "u1", ground, "b")  # 相邻空格
        self.assertTrue(near, near.reason)
        far = check_target(self.state, "u1", ground, "d")  # 两格外的空格
        self.assertFalse(far)
        self.assertIn("必须与施法者相邻", far.reason)
        self.assertEqual(valid_targets(self.state, "u1", ground), ["b", "c"])

    def test_10_dead_caster(self) -> None:
        self.add("u1", "a")
        self.add("e1", "b", side="blue")
        self.state.incapacitate("u1")
        check = check_target(self.state, "u1", self.strike, "b")
        self.assertFalse(check)
        self.assertIn("已失去战斗能力", check.reason)
        self.assertEqual(valid_targets(self.state, "u1", self.strike), [])

    def test_11_unknown_cell_or_caster(self) -> None:
        self.add("u1", "a")
        missing_cell = check_target(self.state, "u1", self.strike, "zzz")
        self.assertFalse(missing_cell)
        self.assertIn("不存在", missing_cell.reason)
        missing_caster = check_target(self.state, "ghost", self.strike, "b")
        self.assertFalse(missing_caster)
        self.assertIn("不存在", missing_caster.reason)

    def test_12_target_kind_translation(self) -> None:
        self.add("u1", "a")
        self.add("e1", "b", side="blue")
        caster = self.state.units["u1"]
        self.assertEqual(target_kind(self.state, caster, "a"), "self")
        self.assertEqual(target_kind(self.state, caster, "b"), "other")
        self.assertEqual(target_kind(self.state, caster, "c"), "empty")


if __name__ == "__main__":
    unittest.main(verbosity=2)
