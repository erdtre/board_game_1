"""actions.py + effects.py + journal.py 的验收测试（P4-b）。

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
from engine.effects import EffectContext, EffectError, execute_effects  # noqa: E402
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.tags import TagDef, load_tags  # noqa: E402
from engine.unit import Stat, TagRef, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"
TAG_DIR = ROOT / "data" / "tags"


class ActionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.strike = self.skills["execution_strike"]
        self.mend = self.skills["self_mend"]
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.add("u1", "a", "red")
        self.add("e1", "b", "blue")

    def add(self, uid: str, cell: str, side: str) -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def journal_len(self) -> int:
        return len(self.state.journal)


class TestMove(ActionCase):
    def test_01_move_adjacent(self) -> None:
        before = self.journal_len()
        result = actions.move(self.state, "u1", "c")
        self.assertTrue(result, result.reason)
        self.assertEqual(self.state.units["u1"].cell, "c")
        self.assertEqual(self.state.units["u1"].ap, 4, "移动消耗 1 行动力")
        self.assertEqual(self.journal_len(), before + 1)
        entry = self.state.journal[-1]
        self.assertEqual(entry.kind, "action")
        self.assertEqual(entry.action, "move")
        self.assertEqual(entry.before, "a")
        self.assertEqual(entry.after, "c")

    def test_02_move_rejections(self) -> None:
        ap = self.state.units["u1"].ap
        far = actions.move(self.state, "u1", "d")
        self.assertFalse(far)
        self.assertIn("相邻", far.reason)
        same = actions.move(self.state, "u1", "a")
        self.assertFalse(same)
        occupied = actions.move(self.state, "u1", "b")
        self.assertFalse(occupied)
        self.assertIn("占据", occupied.reason)
        self.assertEqual(self.state.units["u1"].ap, ap, "失败的移动不扣行动力")
        self.assertEqual(self.state.units["u1"].cell, "a")
        self.assertEqual(self.journal_len(), 0, "失败的移动不写日志")

    def test_03_move_without_ap(self) -> None:
        self.state.units["u1"].ap = 0
        result = actions.move(self.state, "u1", "c")
        self.assertFalse(result)
        self.assertIn("行动力不足", result.reason)


class TestMoveCost(ActionCase):
    """行动力价格：移动封顶 3AP/格；「寒冷」把技能和移动都加价 1。"""

    def setUp(self) -> None:
        super().setUp()
        self.book = load_tags(TAG_DIR)
        self.unit_ = self.state.units["u1"]

    def cost(self) -> int:
        return actions.move_cost(self.unit_, self.book)

    def test_01_base_is_one(self) -> None:
        self.assertEqual(self.cost(), 1)
        self.assertEqual(actions.move_cost(self.unit_), 1, "不给标签表时按基础值算")

    def test_02_two_slowing_tags_reach_three(self) -> None:
        self.unit_.tags["chilled"] = TagRef(id="chilled")
        self.assertEqual(self.cost(), 2, "寒冷 +1")
        self.unit_.tags["slowed"] = TagRef(id="slowed")
        self.assertEqual(self.cost(), 3, "寒冷 + 减速 = +2 → 3AP/格（雪原踩流沙就是这个数）")

    def test_03_extra_slow_is_capped(self) -> None:
        self.book.add(TagDef(id="deep_mud", label="深泥", move_cost_add=2))
        self.unit_.tags["chilled"] = TagRef(id="chilled")
        self.unit_.tags["deep_mud"] = TagRef(id="deep_mud")
        self.assertEqual(self.cost(), 3, "1+3 被夹到 +2，绝不能到 4AP/格")

    def test_04_stacks_count_but_still_capped(self) -> None:
        self.unit_.tags["slowed"] = TagRef(id="slowed", stacks=3)
        self.assertEqual(self.cost(), 3, "3 层减速 +3 也封顶")

    def test_05_chilled_costs_all_actions(self) -> None:
        # 「寒冷」用 action_cost_add：移动 +1、技能也 +1
        self.unit_.tags["chilled"] = TagRef(id="chilled")
        self.assertEqual(self.cost(), 2, "寒冷让移动 +1")
        self.assertEqual(actions.skill_cost(self.unit_, self.strike, self.book), 3, "断魂一击 2 + 1")

        ap_before = self.unit_.ap
        result = actions.use_skill(self.state, "u1", self.strike, "b", book=self.book)
        self.assertTrue(result, result.reason)
        self.assertEqual(self.unit_.ap, ap_before - 3, "扣的是加价后的 3 点")

    def test_06_action_cost_add_is_capped(self) -> None:
        self.book.add(TagDef(id="deep_chill", label="严寒", action_cost_add=5))
        self.unit_.tags["deep_chill"] = TagRef(id="deep_chill")
        self.assertEqual(actions.skill_cost(self.unit_, self.strike, self.book), 4, "2 + 封顶 2")
        self.assertEqual(self.cost(), 3, "移动也封顶在 3AP/格")


class TestPassiveAndUnitReactions(ActionCase):
    """v0.8：标签的被动数值（`passive_add`）＋ 角色标签也能"反应"。"""

    def setUp(self) -> None:
        super().setUp()
        self.book = load_tags(TAG_DIR)

    def test_01_passive_add_follows_the_tag(self) -> None:
        # 用真实数据里的 armored.json（passive_add resist +15）
        skill = Skill(
            id="guard",
            ap_cost=0,
            target_kinds=["other"],
            range=1,
            effects=[{"op": "tag_add", "tag": "armored", "duration": 1}],
        )
        e1 = self.state.units["e1"]
        base = e1.resist.value
        self.assertTrue(actions.use_skill(self.state, "u1", skill, "b", book=self.book))
        self.assertEqual(e1.resist.value, base + 15, "挂着护甲就该 +15")

        e1.tick_tags()  # 1 回合到期
        self.assertNotIn("armored", e1.tags)
        self.assertEqual(e1.resist.value, base, "标签到期后被动加成必须一起走")

    def test_02_passive_add_scales_with_stacks(self) -> None:
        self.book.add(TagDef(id="sturdy", label="坚韧", passive_add={"resist": 5}))
        e1 = self.state.units["e1"]
        base = e1.resist.value
        skill = Skill(
            id="harden",
            ap_cost=0,
            target_kinds=["other"],
            range=1,
            effects=[{"op": "tag_add", "tag": "sturdy", "stacks": 2, "duration": None}],
        )
        self.assertTrue(actions.use_skill(self.state, "u1", skill, "b", book=self.book))
        self.assertEqual(e1.resist.value, base + 10, "2 层 = +10")

    def test_03_unit_tag_can_react_to_a_hit(self) -> None:
        self.book.add(
            TagDef(
                id="drenched",
                label="湿透",
                reactions=[
                    {
                        "when": {"damage_type": "fire"},
                        "effects": [{"op": "tag_remove", "tag": "drenched"}],
                    }
                ],
            )
        )
        e1 = self.state.units["e1"]
        e1.add_tag(TagRef(id="drenched"))
        flame = self.skills["flame_bolt"]
        self.assertTrue(actions.use_skill(self.state, "u1", flame, "b", book=self.book))
        self.assertFalse(e1.has_tag("drenched"), "被火打中后湿透该消失")

        triggered = [e for e in self.state.journal if e.op == "reaction"]
        self.assertEqual(len(triggered), 1)
        self.assertEqual(triggered[0].detail["source"], "unit", "日志要能分清是谁被触发")


class TestTagDuration(ActionCase):
    """标签的默认时限：op 不写 `duration` 时，用标签自带的 `duration_default`。"""

    def setUp(self) -> None:
        super().setUp()
        self.book = load_tags(TAG_DIR)

    def probe(self, effects, target: str = "b") -> Skill:
        return Skill(
            id="duration_probe",
            name="时限探针",
            ap_cost=0,
            target_kinds=["other"],
            range=1,
            effects=effects,
        )

    def test_01_unit_tag_falls_back_to_default(self) -> None:
        # wet.json 的 duration_default 是 2
        skill = self.probe([{"op": "tag_add", "tag": "wet"}])
        self.assertTrue(actions.use_skill(self.state, "u1", skill, "b", book=self.book))
        self.assertEqual(self.state.units["e1"].tags["wet"].duration, 2)

    def test_02_explicit_null_means_permanent(self) -> None:
        skill = self.probe([{"op": "tag_add", "tag": "wet", "duration": None}])
        self.assertTrue(actions.use_skill(self.state, "u1", skill, "b", book=self.book))
        self.assertIsNone(
            self.state.units["e1"].tags["wet"].duration, "显式写 null 就是不限时"
        )

    def test_03_cell_tag_falls_back_to_default(self) -> None:
        # burning_ground.json 的 duration_default 是 2
        skill = self.probe([{"op": "cell_tag_add", "tag": "burning_ground"}])
        self.assertTrue(actions.use_skill(self.state, "u1", skill, "b", book=self.book))
        refs = self.state.cell_tags_of("b")
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0].duration, 2)


class TestCellReactions(ActionCase):
    """地块反应：命中之后加/减地块标签；`when` 列表 = 全部满足。"""

    def setUp(self) -> None:
        super().setUp()
        self.book = load_tags(TAG_DIR)
        self.flame = self.skills["flame_bolt"]
        # 这一组测的是"地块反应"，与生死无关。D10 之后 flame_bolt 会掷斩杀判定，
        # 目标一旦被打死，第二次施法就报"目标类型不符"——把抗性拉满让它永远不死。
        self.state.units["e1"].resist = Stat(1000.0)

    def cast(self, cell: str = "b"):
        return actions.use_skill(self.state, "u1", self.flame, cell, book=self.book)

    def test_01_fire_on_flammable_starts_burning(self) -> None:
        self.state.add_cell_tag("b", TagRef(id="flammable"))
        self.assertTrue(self.cast())
        self.assertTrue(self.state.has_cell_tag("b", "burning_ground"))

    def test_02_second_fire_upgrades_to_flame_field(self) -> None:
        self.state.add_cell_tag("b", TagRef(id="flammable"))
        self.assertTrue(self.cast())
        self.assertTrue(self.state.has_cell_tag("b", "burning_ground"))

        self.state.units["u1"].ap = 5
        self.assertTrue(self.cast())
        self.assertFalse(
            self.state.has_cell_tag("b", "burning_ground"), "燃烧地表被反应移除了"
        )
        self.assertTrue(self.state.has_cell_tag("b", "flame_field"), "升级成火海")

        removed = [
            e.detail["tag"]
            for e in self.state.journal
            if e.op == "cell_tag_remove" and e.detail.get("removed")
        ]
        self.assertIn("flammable", removed, "第一次着火就该把易燃物烧掉（v0.9 的选择）")
        self.assertIn("burning_ground", removed, "第二次打火把燃烧地表换成火海")

    def test_03_when_list_means_and(self) -> None:
        book = load_tags(TAG_DIR)
        book.add(
            TagDef(
                id="oil",
                label="油污",
                scope="cell",
                reactions=[
                    {
                        "when": [{"damage_type": "fire"}, {"cell_has": "flammable"}],
                        "effects": [{"op": "cell_tag_add", "tag": "flame_field"}],
                    }
                ],
            )
        )
        self.state.add_cell_tag("b", TagRef(id="oil"))
        self.assertTrue(actions.use_skill(self.state, "u1", self.flame, "b", book=book))
        self.assertFalse(
            self.state.has_cell_tag("b", "flame_field"), "本格没有易燃物，两个条件不都成立"
        )

        self.state.add_cell_tag("b", TagRef(id="flammable"))
        self.state.units["u1"].ap = 5
        self.assertTrue(actions.use_skill(self.state, "u1", self.flame, "b", book=book))
        self.assertTrue(self.state.has_cell_tag("b", "flame_field"), "两个条件都满足才触发")

    def test_04_remove_missing_tag_is_logged_not_crash(self) -> None:
        skill = Skill(
            id="brush_away",
            name="清场",
            ap_cost=1,
            target_kinds=["other"],
            range=1,
            effects=[{"op": "cell_tag_remove", "tag": "burning_ground"}],
        )
        result = actions.use_skill(self.state, "u1", skill, "b")
        self.assertTrue(result, result.reason)
        entry = [e for e in self.state.journal if e.op == "cell_tag_remove"][-1]
        self.assertFalse(entry.detail["removed"])
        self.assertIn("本来就不在", entry.note)


class TestUseSkill(ActionCase):
    def test_04_strike_applies_damage(self) -> None:
        before = self.journal_len()
        # 钉死掷骰：这一下不能把人打死，否则会多一条「移出棋盘」的日志，条目数就对不上
        result = actions.use_skill(self.state, "u1", self.strike, "b", rng=random.Random(5))
        self.assertTrue(result, result.reason)
        self.assertEqual(self.state.units["u1"].ap, 3, "断魂一击消耗 2 行动力")
        self.assertEqual(self.state.units["e1"].damage_of("physical"), 15)

        entries = self.state.journal.entries[before:]
        self.assertEqual(len(entries), 3, "一条动作头 + 一条伤害 + 一条判定")
        self.assertEqual(entries[0].kind, "action")
        self.assertEqual(entries[0].action, "use_skill")
        self.assertEqual(entries[1].op, "damage_add")
        self.assertEqual(entries[1].before, 0)
        self.assertEqual(entries[1].after, 15)
        self.assertEqual(entries[2].op, "death_check")

    def test_05_out_of_range_changes_nothing(self) -> None:
        self.state.units["e1"].cell = "d"  # a -> d 两步
        ap = self.state.units["u1"].ap
        before = self.journal_len()
        result = actions.use_skill(self.state, "u1", self.strike, "d")
        self.assertFalse(result)
        self.assertIn("超出射程", result.reason)
        self.assertEqual(self.state.units["u1"].ap, ap, "失败的施法不扣行动力")
        self.assertEqual(self.journal_len(), before, "失败的施法不写日志")

    def test_06_heal_clamped_at_zero(self) -> None:
        self.state.units["u1"].add_damage("physical", 12)
        ok = actions.use_skill(self.state, "u1", self.mend, "a")
        self.assertTrue(ok, ok.reason)
        self.assertEqual(self.state.units["u1"].damage_of("physical"), 7)
        self.assertEqual(self.state.units["u1"].ap, 4)

        # 只剩 3 点，减 5 之后只能到 0
        self.state.units["u1"].ap = 3
        actions.use_skill(self.state, "u1", self.mend, "a")
        self.assertEqual(self.state.units["u1"].damage_of("physical"), 2, "12-5-5=2")

    def test_07_death_check_runs_and_is_logged(self) -> None:
        actions.use_skill(self.state, "u1", self.strike, "b")
        checks = [e for e in self.state.journal if e.kind == "check"]
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0].op, "death_check")
        self.assertIn("probability", checks[0].detail)
        self.assertIn("roll", checks[0].detail)
        self.assertIn("incapacitated", checks[0].detail)
        self.assertIn("失能概率", checks[0].note)

    def test_08_cell_tags_on_adjacent(self) -> None:
        ground = Skill(
            id="fire_field",
            name="火海",
            ap_cost=1,
            target_kinds=["empty"],
            range=1,
            effects=[
                {
                    "op": "cell_tag_add",
                    "selector": "adjacent",
                    "tag": "flame_field",
                    "duration": 2,
                    "params": {"per_turn": 5},
                }
            ],
        )
        result = actions.use_skill(self.state, "u1", ground, "c")
        self.assertTrue(result, result.reason)
        # a 的相邻格是 b、c
        self.assertTrue(self.state.has_cell_tag("b", "flame_field"))
        self.assertTrue(self.state.has_cell_tag("c", "flame_field"))
        self.assertFalse(self.state.has_cell_tag("a", "flame_field"))
        added = [e for e in self.state.journal if e.op == "cell_tag_add"]
        self.assertEqual(len(added), 2, "每格一条日志")
        self.assertEqual(added[0].before, 0)
        self.assertEqual(added[0].after, 1)

    def test_09_unknown_op_raises(self) -> None:
        broken = Skill(
            id="broken",
            ap_cost=0,
            target_kinds=["other"],
            range=1,
            effects=[{"op": "explode_everything"}],
        )
        with self.assertRaises(EffectError):
            actions.use_skill(self.state, "u1", broken, "b")

    def test_10_dead_target_skips_remaining_effects(self) -> None:
        target = self.state.units["e1"]
        target.incapacitate()
        ctx = EffectContext(
            state=self.state,
            target_cell="b",
            caster=self.state.units["u1"],
            target_unit=target,
            skill=self.strike,
        )
        before = self.journal_len()
        execute_effects(ctx, [{"op": "damage_add", "type": "physical", "amount": 5}])
        self.assertEqual(self.journal_len(), before + 1)
        self.assertIn("失去战斗能力", self.state.journal[-1].note)
        self.assertEqual(target.damage_of("physical"), 0, "尸体不再受伤")


class TestJournal(ActionCase):
    def test_11_journal_survives_save_load(self) -> None:
        actions.move(self.state, "u1", "c")
        actions.use_skill(self.state, "u1", self.mend, "c")
        data = self.state.to_dict()
        back = GameState.from_dict(data)
        self.assertEqual(back.to_dict(), data)
        self.assertEqual(len(back.journal), len(self.state.journal))
        self.assertEqual(back.journal[0].action, "move")
        self.assertEqual(back.journal[1].action, "use_skill")

    def test_12_copy_is_independent(self) -> None:
        actions.move(self.state, "u1", "c")
        snapshot = self.state.copy()
        snapshot_len = len(snapshot.journal)
        actions.use_skill(self.state, "u1", self.mend, "c")
        self.assertEqual(len(snapshot.journal), snapshot_len, "副本的日志不能被原状态改动")
        self.assertGreater(len(self.state.journal), snapshot_len)
        self.assertEqual(snapshot.units["u1"].cell, "c", "副本要保留当时的位置")


if __name__ == "__main__":
    unittest.main(verbosity=2)
