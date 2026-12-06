"""tags.py + hooks.py 的验收测试（P5-a，12 条）。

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
from engine.state import GameState  # noqa: E402
from engine.tags import TagBook, TagDef, TagError, load_tags  # noqa: E402
from engine.turn import begin_round, begin_turn, end_round, end_turn, is_round_over  # noqa: E402
from engine.unit import TagRef, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
TAG_DIR = ROOT / "data" / "tags"


class TagCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.book = load_tags(TAG_DIR)
        self.state = GameState(board=self.board)

    def add(self, uid: str = "u1", cell: str = "a", side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit


class TestTagLoading(TagCase):
    def test_01_load_tags(self) -> None:
        # 只断言"包含"：data/tags/ 会持续增加标签（fire、ranged 之类只是显示名）
        self.assertTrue(
            {"execution", "flame_field", "poisoned", "undead"} <= set(self.book.ids()),
            f"缺少基础标签：{self.book.ids()}",
        )
        poison = self.book.require("poisoned")
        self.assertEqual(poison.label, "中毒")
        self.assertTrue(poison.stackable)
        self.assertTrue(poison.scale_by_stacks)
        self.assertEqual(len(poison.effects_at("turn_start")), 1)
        self.assertEqual(self.book.require("undead").effects_at("turn_start"), [])
        self.assertIsNone(self.book.get("nope"))

    def test_02_bad_definition_rejected(self) -> None:
        with self.assertRaises(TagError):
            TagDef(id="x", hooks={"on_move": []})  # 不支持的时机
        with self.assertRaises(TagError):
            TagDef(id="x", hooks={"turn_start": "nope"})  # 不是列表
        with self.assertRaises(TagError):
            TagDef(id="x", hooks={"turn_start": [{"type": "damage_add"}]})  # 缺 op
        with self.assertRaises(TagError):
            TagDef(id="x", duration_default=-1)
        with self.assertRaises(TagError):
            TagDef(id="")
        book = TagBook()
        book.add(TagDef(id="x"))
        with self.assertRaises(TagError):
            book.add(TagDef(id="x"))


class TestHooks(TagCase):
    def test_03_poison_at_turn_start(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.damage_of("poison"), 3)

    def test_04_poison_scales_with_stacks(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        unit.add_tag(TagRef("poisoned", duration=3))
        self.assertEqual(unit.tags["poisoned"].stacks, 2)
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.damage_of("poison"), 6, "2 层中毒一次掉 6")

    def test_05_begin_turn_is_idempotent(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        begin_turn(self.state, self.book)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.damage_of("poison"), 3, "重复调用不能重复扣血")

    def test_06_poison_expires(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=1))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertTrue(unit.has_tag("poisoned"))
        end_turn(self.state, self.book)
        self.assertFalse(unit.has_tag("poisoned"), "duration=1 在回合结束时到期")

    def test_07_cell_tag_hurts_occupant(self) -> None:
        unit = self.add(cell="a")
        self.state.add_cell_tag("a", TagRef("flame_field", duration=2))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.damage_of("fire"), 5)

    def test_08_own_tags_before_cell_tags(self) -> None:
        unit = self.add(cell="a")
        unit.add_tag(TagRef("poisoned", duration=3))
        self.state.add_cell_tag("a", TagRef("flame_field", duration=2))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.damage_of("poison"), 3)
        self.assertEqual(unit.damage_of("fire"), 5)

        types = [
            e.detail.get("type")
            for e in self.state.journal
            if e.op == "damage_add"
        ]
        self.assertEqual(types, ["poison", "fire"], "自身标签必须先于地块标签结算")

    def test_09_no_book_means_no_hooks(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        begin_round(self.state)
        begin_turn(self.state)  # 不传 book
        self.assertEqual(unit.damage_of("poison"), 0)
        self.assertEqual(len(self.state.journal), 1, "只有轮开始那条日志")

    def test_10_missing_definition_warns(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("cursed"))  # 没有 cursed.json
        begin_round(self.state)
        begin_turn(self.state, self.book)
        self.assertEqual(unit.total_damage(), 0)
        notes = [e.note for e in self.state.journal if "没有定义" in e.note]
        self.assertEqual(len(notes), 1)
        self.assertIn("cursed", notes[0])

    def test_11_duration_decrements_at_turn_end(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        end_turn(self.state, self.book)
        self.assertEqual(unit.tags["poisoned"].duration, 2)


class TestRoundEnd(TagCase):
    def test_12_end_round_ticks_cell_tags_once(self) -> None:
        self.add()
        self.state.add_cell_tag("a", TagRef("flame_field", duration=2))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        end_turn(self.state, self.book)
        self.assertTrue(is_round_over(self.state))

        self.assertEqual(end_round(self.state), {})
        self.assertEqual(self.state.cell_tags_of("a")[0].duration, 1)
        # 重复收尾不能再扣
        self.assertEqual(end_round(self.state), {})
        self.assertEqual(self.state.cell_tags_of("a")[0].duration, 1, "重复调用不能多扣一次")

    def test_13_end_round_before_finish_raises(self) -> None:
        self.add()
        self.add("u2", "b")
        begin_round(self.state)
        with self.assertRaises(Exception):
            end_round(self.state)


class TestPersistenceWithHooks(TagCase):
    def test_14_hook_state_survives_save_load(self) -> None:
        unit = self.add()
        unit.add_tag(TagRef("poisoned", duration=3))
        begin_round(self.state)
        begin_turn(self.state, self.book)
        data = self.state.to_dict()
        back = GameState.from_dict(data)
        self.assertEqual(back.to_dict(), data)
        self.assertEqual(back.turn_started_for, "u1")
        self.assertFalse(back.round_closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
