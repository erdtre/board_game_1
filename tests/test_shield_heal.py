"""`on_expire` 钩子 + `damage_remove`（减总伤）op 的验收测试。

对应 HANDOFF §7.6 的第 2、4 项，以及配套的「盾墙 / 治疗术」两个技能。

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

from engine import actions, turn  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.effects import EffectError  # noqa: E402
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.tags import TagBook, TagDef, load_tags  # noqa: E402
from engine.unit import TagRef, Unit, apply_passive, clear_passive, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"
TAG_DIR = ROOT / "data" / "tags"


class PartCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.book = load_tags(TAG_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def end_turn_for(self, unit: Unit, book: TagBook | None = None) -> None:
        """把这一轮设成"只有它在排队"，然后正常走一遍 end_turn。"""
        self.state.turn_order = [unit.id]
        self.state.turn_index = 0
        self.state.active_unit_id = unit.id
        turn.end_turn(self.state, book or self.book)

    def ops(self) -> list[str]:
        return [e.op for e in self.state.journal]


class TestOnExpire(PartCase):
    def test_01_fires_when_timer_runs_out(self) -> None:
        tag_def = self.book.require("armored")
        self.u1.add_tag(TagRef(id="armored", duration=1))
        apply_passive(self.u1, tag_def)
        resist_with_armor = self.u1.resist.value

        self.end_turn_for(self.u1)

        self.assertFalse(self.u1.has_tag("armored"), "1 回合的标签应该到期")
        self.assertLess(self.u1.resist.value, resist_with_armor, "被动加成要跟着标签走")
        self.assertIn("on_expire", self.ops())
        # on_expire 里的 log op 也要跑出来
        self.assertTrue(
            any(e.op == "log" and "碎裂" in e.note for e in self.state.journal.entries),
            [e.note for e in self.state.journal.entries],
        )

    def test_02_manual_remove_is_not_expire(self) -> None:
        self.u1.add_tag(TagRef(id="armored", duration=5))
        apply_passive(self.u1, self.book.require("armored"))
        self.u1.remove_tag("armored")
        clear_passive(self.u1, "armored")

        self.end_turn_for(self.u1)

        self.assertNotIn("on_expire", self.ops(), "主动移除不算到期")

    def test_03_does_not_fire_before_timer(self) -> None:
        self.u1.add_tag(TagRef(id="armored", duration=3))
        apply_passive(self.u1, self.book.require("armored"))

        self.end_turn_for(self.u1)

        self.assertTrue(self.u1.has_tag("armored"))
        self.assertNotIn("on_expire", self.ops())

    def test_04_no_double_fire_next_turn(self) -> None:
        self.u1.add_tag(TagRef(id="armored", duration=1))
        apply_passive(self.u1, self.book.require("armored"))
        self.end_turn_for(self.u1)
        first = self.ops().count("on_expire")

        self.end_turn_for(self.u1)  # 下一回合：标签已经没了

        self.assertEqual(self.ops().count("on_expire"), first)

    def test_05_stacks_do_not_multiply_expire(self) -> None:
        # 到期按 1 次结算：层数已经随标签消失，不该再乘
        boom = TagDef(
            id="stackboom",
            label="叠爆",
            stackable=True,
            scale_by_stacks=True,
            hooks={"on_expire": [{"op": "damage_add", "type": "fire", "amount": 1}]},
        )
        book = TagBook({"stackboom": boom})
        self.u1.add_tag(TagRef(id="stackboom", duration=1, stacks=3))

        self.end_turn_for(self.u1, book)

        self.assertAlmostEqual(self.u1.damage_of("fire"), 1.0, places=3)

    def test_06_expire_works_when_cell_tags_exist(self) -> None:
        # 别踩坏地块标签那条路：到期的是角色标签，地块标签照常倒计时
        self.state.add_cell_tag("a", TagRef(id="mud", duration=2))
        self.u1.add_tag(TagRef(id="armored", duration=1))
        apply_passive(self.u1, self.book.require("armored"))

        self.end_turn_for(self.u1)

        self.assertIn("on_expire", self.ops())
        self.assertTrue(self.state.cell_tags.get("a"), "地块标签不该被角色到期牵连")


class TestDamageRemove(PartCase):
    def heal_skill(self, **params) -> Skill:
        return Skill.from_dict(
            {
                "id": "test_heal",
                "name": "测试治疗",
                "ap_cost": 1,
                "target_kinds": ["self"],
                "range": 0,
                "effects": [{"op": "damage_remove", **params}],
            }
        )

    def test_01_removes_from_total_across_types(self) -> None:
        self.u1.add_damage("physical", 5)
        self.u1.add_damage("fire", 5)

        result = actions.use_skill(self.state, "u1", self.heal_skill(amount=8), "a")

        self.assertTrue(result, result.reason)
        self.assertAlmostEqual(self.u1.total_damage(None), 2.0, places=3)

    def test_02_typed_removal_only_touches_that_type(self) -> None:
        self.u1.add_damage("physical", 5)
        self.u1.add_damage("fire", 5)

        result = actions.use_skill(
            self.state, "u1", self.heal_skill(amount=8, type="fire"), "a"
        )

        self.assertTrue(result, result.reason)
        self.assertAlmostEqual(self.u1.damage_of("fire"), 0.0, places=3)
        self.assertAlmostEqual(self.u1.damage_of("physical"), 5.0, places=3)

    def test_03_never_goes_negative(self) -> None:
        self.u1.add_damage("physical", 3)

        actions.use_skill(self.state, "u1", self.heal_skill(amount=8), "a")

        self.assertAlmostEqual(self.u1.total_damage(None), 0.0, places=3)

    def test_04_rejects_zero_or_negative_amount(self) -> None:
        self.u1.add_damage("physical", 3)
        for bad in (0, -5):
            with self.assertRaises(EffectError):
                actions.use_skill(self.state, "u1", self.heal_skill(amount=bad), "a")

    def test_05_writes_journal_entry(self) -> None:
        self.u1.add_damage("physical", 10)
        actions.use_skill(self.state, "u1", self.heal_skill(amount=4), "a")

        entries = [e for e in self.state.journal.entries if e.op == "damage_remove"]
        self.assertEqual(len(entries), 1)
        self.assertAlmostEqual(float(entries[0].before), 10.0, places=3)
        self.assertAlmostEqual(float(entries[0].after), 6.0, places=3)


class TestNewSkills(PartCase):
    def test_01_shield_wall_grants_armor(self) -> None:
        base = self.u1.resist.value

        result = actions.use_skill(
            self.state, "u1", self.skills["shield_wall"], "a", book=self.book
        )

        self.assertTrue(result, result.reason)
        self.assertTrue(self.u1.has_tag("armored"))
        self.assertAlmostEqual(self.u1.resist.value, base + 15, places=3)
        self.assertAlmostEqual(self.u1.ap, 3, places=3, msg="盾墙 2AP")

    def test_02_shield_wall_falls_off_after_two_turns(self) -> None:
        base = self.u1.resist.value
        actions.use_skill(self.state, "u1", self.skills["shield_wall"], "a", book=self.book)

        self.end_turn_for(self.u1)   # 剩 1
        self.assertTrue(self.u1.has_tag("armored"))
        self.end_turn_for(self.u1)   # 到期

        self.assertFalse(self.u1.has_tag("armored"))
        self.assertAlmostEqual(self.u1.resist.value, base, places=3)

    def test_03_heal_wounds_self(self) -> None:
        self.u1.add_damage("fire", 6)
        self.u1.add_damage("physical", 6)

        result = actions.use_skill(self.state, "u1", self.skills["heal_wounds"], "a")

        self.assertTrue(result, result.reason)
        self.assertAlmostEqual(self.u1.total_damage(None), 4.0, places=3)

    def test_04_heal_wounds_adjacent_ally(self) -> None:
        ally = self.add("u2", "b", "red")
        ally.add_damage("fire", 10)

        result = actions.use_skill(self.state, "u1", self.skills["heal_wounds"], "b")

        self.assertTrue(result, result.reason)
        self.assertAlmostEqual(ally.total_damage(None), 2.0, places=3)

    def test_05_heal_wounds_respects_range(self) -> None:
        far = self.add("u3", "e", "red")
        far.add_damage("fire", 10)

        result = actions.use_skill(self.state, "u1", self.skills["heal_wounds"], "e")

        self.assertFalse(result)
        self.assertAlmostEqual(far.total_damage(None), 10.0, places=3)


if __name__ == "__main__":
    unittest.main()

class TestCellExpire(PartCase):
    """地块标签的 on_expire：和角色标签同一套语义（到期才触发）。"""

    def cell_book(self, tag: TagDef) -> TagBook:
        return TagBook({tag.id: tag})

    def test_01_fires_on_occupant(self) -> None:
        tag = TagDef(
            id="hot_ground",
            label="灼热地面",
            scope="cell",
            hooks={"on_expire": [{"op": "damage_add", "type": "fire", "amount": 2}]},
        )
        book = self.cell_book(tag)
        self.state.add_cell_tag("a", TagRef(id="hot_ground", duration=1))

        turn.end_round(self.state, book)

        self.assertAlmostEqual(self.u1.damage_of("fire"), 2.0, places=3)
        self.assertIn("on_expire", self.ops())

    def test_02_runs_once_without_occupant(self) -> None:
        tag = TagDef(
            id="quiet_ground",
            label="安静地面",
            scope="cell",
            hooks={"on_expire": [{"op": "log", "text": "安静下来了"}]},
        )
        book = self.cell_book(tag)
        self.state.add_cell_tag("b", TagRef(id="quiet_ground", duration=1))

        turn.end_round(self.state, book)

        self.assertTrue(
            any(e.op == "log" and "安静" in e.note for e in self.state.journal.entries),
            [e.note for e in self.state.journal.entries],
        )

    def test_03_fires_once_even_with_several_occupants(self) -> None:
        tag = TagDef(
            id="hot_ground",
            label="灼热地面",
            scope="cell",
            hooks={"on_expire": [{"op": "damage_add", "type": "fire", "amount": 1}]},
        )
        book = self.cell_book(tag)
        u2 = self.add("u2", "b", "blue")
        u2.cell = "a"           # 同格多人是合法的（连续坐标下就是挤在一起）
        u2.pos = (0.5, 0.3)
        self.state.add_cell_tag("a", TagRef(id="hot_ground", duration=1))

        turn.end_round(self.state, book)

        self.assertAlmostEqual(self.u1.damage_of("fire"), 1.0, places=3)
        self.assertAlmostEqual(u2.damage_of("fire"), 1.0, places=3)

    def test_04_round_close_is_idempotent(self) -> None:
        tag = TagDef(
            id="hot_ground",
            label="灼热地面",
            scope="cell",
            hooks={"on_expire": [{"op": "damage_add", "type": "fire", "amount": 3}]},
        )
        book = self.cell_book(tag)
        self.state.add_cell_tag("a", TagRef(id="hot_ground", duration=1))

        turn.end_round(self.state, book)
        again = turn.end_round(self.state, book)

        self.assertEqual(again, {})
        self.assertAlmostEqual(self.u1.damage_of("fire"), 3.0, places=3)

    def test_05_no_book_means_no_hook(self) -> None:
        self.state.add_cell_tag("a", TagRef(id="burning_ground", duration=1))

        turn.end_round(self.state)      # 纯净模式：只倒计时，不跑钩子

        self.assertNotIn("on_expire", self.ops())
        self.assertFalse(self.state.has_cell_tag("a", "burning_ground"))

    def test_06_real_tag_burning_ground_logs(self) -> None:
        # 数据侧的载体：燃烧地表到期 →「火熄了」
        self.state.add_cell_tag("a", TagRef(id="burning_ground", duration=1))

        turn.end_round(self.state, self.book)

        self.assertTrue(
            any(e.op == "log" and "火熄了" in e.note for e in self.state.journal.entries),
            [e.note for e in self.state.journal.entries],
        )
