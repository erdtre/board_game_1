"""unit.py + state.py 的验收测试，对应 docs/02-tasks.md 第 5 节的 14 条。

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
from engine.state import GameState, StateError  # noqa: E402
from engine.unit import (  # noqa: E402
    Modifier,
    Stat,
    TagRef,
    Unit,
    UnitTemplate,
    load_template,
)

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)

    def new_state(self) -> GameState:
        return GameState(board=self.board)

    def new_unit(self, uid: str = "u1", cell: str | None = None, side: str = "red") -> Unit:
        return Unit.from_template(self.tpl, uid, side=side, cell=cell)


class TestUnit(BaseCase):
    def test_01_template_copy_is_independent(self) -> None:
        unit = self.new_unit("u1", "a")
        unit.add_resist(10)
        unit.add_damage("physical", 5)
        self.assertEqual(self.tpl.resist, 50, "改实例不能影响模板")
        self.assertEqual(self.tpl.damage, {}, "模板的初始伤害不应被实例污染")
        self.assertEqual(unit.resist.as_int, 60)
        self.assertEqual(unit.damage_of("physical"), 5)
        self.assertEqual(unit.name, "骷髅兵", "名字取自模板")
        self.assertEqual(unit.initiative.as_int, 10)

    def test_02_ap_starts_full(self) -> None:
        unit = self.new_unit()
        self.assertEqual(unit.ap, 5)
        self.assertEqual(unit.ap_max.value, 5)

    def test_03_damage_accumulates(self) -> None:
        unit = self.new_unit()
        unit.add_damage("physical", 15)
        unit.add_damage("physical", 10)
        unit.add_damage("poison", 3)
        self.assertEqual(unit.damage_of("physical"), 25)
        self.assertEqual(unit.damage_of("poison"), 3)
        self.assertEqual(unit.total_damage(), 28)
        self.assertEqual(unit.total_damage({"physical"}), 25)
        self.assertEqual(unit.total_damage({"mind"}), 0, "没积累过的类型算 0")

    def test_04_damage_never_negative(self) -> None:
        unit = self.new_unit()
        unit.add_damage("physical", 5)
        unit.add_damage("physical", -100)
        self.assertEqual(unit.damage_of("physical"), 0)

    def test_05_resist_has_no_upper_cap(self) -> None:
        # 抗性不再封顶 100：指数公式自己收敛，所以 +150 就是实实在在的 200
        unit = self.new_unit()
        unit.add_resist(150)
        self.assertEqual(unit.resist.as_int, 200)
        # 但下限仍是 0——"溃逃 −1000"只能把抗性拍到 0，拍不到负数
        unit.add_resist(-500)
        self.assertEqual(unit.resist.as_int, 0)

    def test_06_stat_modifiers(self) -> None:
        # 加法 → 乘法 → 截断
        s = Stat(base=10, minimum=0, maximum=100)
        s.add_modifier(Modifier("buff", "add", 5))
        self.assertEqual(s.value, 15)
        s.add_modifier(Modifier("rage", "mul", 2))
        self.assertEqual(s.value, 30)
        s.add_modifier(Modifier("cap", "add", 100))
        self.assertEqual(s.value, 100, "必须截断到 maximum")

        # set 类：priority 高者胜出
        s2 = Stat(base=10)
        s2.add_modifier(Modifier("low", "set", 99, priority=1))
        s2.add_modifier(Modifier("high", "set", 7, priority=5))
        self.assertEqual(s2.value, 7)

        # 同 id 覆盖，不堆两条
        s2.add_modifier(Modifier("high", "set", 8, priority=5))
        self.assertEqual(len([m for m in s2.modifiers if m.id == "high"]), 1)
        self.assertEqual(s2.value, 8)

    def test_07_modifier_and_tag_expiry(self) -> None:
        s = Stat(base=10)
        s.add_modifier(Modifier("buff", "add", 5, duration=2))
        self.assertEqual(s.value, 15)
        self.assertEqual(s.tick(), [], "第一回合还没到期")
        self.assertEqual(s.tick(), ["buff"])
        self.assertEqual(s.value, 10)

        unit = self.new_unit()
        unit.add_tag(TagRef("poisoned", {"per_turn": 3}, duration=2))
        self.assertTrue(unit.has_tag("poisoned"))
        self.assertEqual(unit.tick_tags(), [])
        self.assertEqual(unit.tick_tags(), ["poisoned"])
        self.assertFalse(unit.has_tag("poisoned"))

    def test_08_tag_merge(self) -> None:
        unit = self.new_unit()
        unit.add_tag(TagRef("poisoned", {"per_turn": 3}, duration=3))
        unit.add_tag(TagRef("poisoned", {"per_turn": 9, "note": "x"}, duration=5))
        # 注意：模板自带 undead，所以 tags 里本来就是 2 个元素，不能断言 len == 1
        self.assertEqual(
            len([t for t in unit.tags.values() if t.id == "poisoned"]),
            1,
            "同 id 只能有一条",
        )
        tag = unit.tags["poisoned"]
        self.assertEqual(tag.stacks, 2)
        self.assertEqual(tag.params["per_turn"], 3, "已有参数优先，不被后来的覆盖")
        self.assertEqual(tag.params["note"], "x", "新参数补充进来")
        self.assertEqual(tag.duration, 5, "时限取长者")

        unit.add_tag(TagRef("undead"))
        unit.add_tag(TagRef("undead"))
        self.assertIsNone(unit.tags["undead"].duration, "任一方永久则永久")


class TestState(BaseCase):
    def test_09_two_units_same_cell(self) -> None:
        state = self.new_state()
        state.place(self.new_unit("u1"), "a")
        with self.assertRaises(StateError):
            state.place(self.new_unit("u2", side="blue"), "a")
        state.place(self.new_unit("u2", side="blue"), "b")
        self.assertEqual(state.unit_at("b").id, "u2")  # type: ignore[union-attr]

    def test_10_kill(self) -> None:
        state = self.new_state()
        state.place(self.new_unit("u1"), "a")
        state.incapacitate("u1")
        self.assertFalse(state.units["u1"].standing)
        self.assertIsNone(state.units["u1"].cell)
        self.assertIsNone(state.unit_at("a"))
        state.validate()  # 不应抛错

    def test_11_cell_tags(self) -> None:
        state = self.new_state()
        state.add_cell_tag("d", TagRef("flame_field", {"per_turn": 5}, duration=2))
        self.assertTrue(state.has_cell_tag("d", "flame_field"))
        self.assertEqual(state.cell_tags_of("d")[0].params["per_turn"], 5)

        state.add_cell_tag("d", TagRef("flame_field", {"per_turn": 5}, duration=4))
        self.assertEqual(len(state.cell_tags_of("d")), 1)
        self.assertEqual(state.cell_tags_of("d")[0].stacks, 2)
        self.assertEqual(state.cell_tags_of("d")[0].duration, 4, "时限取长者，所以是 4 不是 2")

        # 时限已被合并成 4，要走 4 次回合才到期
        self.assertEqual(state.tick_cell_tags(), {})  # 4 -> 3
        self.assertEqual(state.tick_cell_tags(), {})  # 3 -> 2
        self.assertEqual(state.tick_cell_tags(), {})  # 2 -> 1
        self.assertEqual(state.tick_cell_tags(), {"d": ["flame_field"]})  # 1 -> 0
        self.assertEqual(state.cell_tags_of("d"), [])
        self.assertNotIn("d", state.cell_tags, "空列表要清掉，别留空壳")

    def test_12_dict_round_trip(self) -> None:
        state = self.new_state()
        u1 = self.new_unit("u1", side="red")
        u2 = self.new_unit("u2", side="blue")
        state.place(u1, "a")
        state.place(u2, "e")
        u1.add_damage("physical", 24)
        u1.add_damage("poison", 3)
        u2.add_resist(-10)
        state.add_cell_tag("d", TagRef("flame_field", {"per_turn": 5}, duration=2))
        state.round_no = 3
        state.active_unit_id = "u1"

        once = state.to_dict()
        again = GameState.from_dict(once).to_dict()
        self.assertEqual(once, again)

    def test_13_save_load_file(self) -> None:
        state = self.new_state()
        state.place(self.new_unit("u1", side="red"), "c")
        state.units["u1"].add_damage("physical", 12)
        state.add_cell_tag("c", TagRef("flame_field", {"per_turn": 5}, duration=2))

        path = ROOT / "save" / "_test_save.json"
        try:
            state.save(path)
            self.assertTrue(path.is_file())
            back = GameState.load(path)
            self.assertEqual(back.units["u1"].name, "骷髅兵", "中文不能丢")
            self.assertEqual(back.units["u1"].damage_of("physical"), 12)
            self.assertTrue(back.has_cell_tag("c", "flame_field"))
            self.assertEqual(back.to_dict(), state.to_dict())
        finally:
            if path.exists():
                path.unlink()

    def test_14_invalid_cell_rejected(self) -> None:
        state = self.new_state()
        state.place(self.new_unit("u1"), "a")
        state.units["u1"].cell = "zzz"
        with self.assertRaises(StateError):
            state.validate()


if __name__ == "__main__":
    unittest.main(verbosity=2)

class TestPatchRule(BaseCase):
    """`patch` 只属于地块单位：战斗员带了它会让"同片一槽"的逻辑串味。"""

    def test_01_combatant_with_patch_rejected(self) -> None:
        state = self.new_state()
        unit = self.new_unit("u1", "a")
        unit.patch = "lava"
        state.place(unit, "a")

        with self.assertRaises(StateError):
            state.validate()

    def test_02_zone_with_patch_is_fine(self) -> None:
        state = self.new_state()
        zone = Unit(id="z1", name="z1", kind="zone", side="neutral", cell="b",
                    initiative=Stat(3), ap=3.0, patch="lava")
        state.place(zone, "b")
        state.validate()          # 不抛就行
