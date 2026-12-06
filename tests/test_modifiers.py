"""modifiers.py 的验收测试（P5-b，12 条）。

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

from engine import actions  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.modifiers import (  # noqa: E402
    ModifierError,
    apply_modifiers,
    collect_modifiers,
)
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.tags import TagBook, TagDef, load_tags  # noqa: E402
from engine.unit import TagRef, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"
TAG_DIR = ROOT / "data" / "tags"


def attack_skill(effects, tags=("physical",), ap_cost=1, range_=1) -> Skill:
    return Skill(
        id="test_skill",
        name="测试技能",
        tag_ids=list(tags),
        ap_cost=ap_cost,
        target_kinds=["other"],
        range=range_,
        effects=effects,
    )


class ModCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.book = load_tags(TAG_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.flame = self.skills["flame_bolt"]
        self.bolt = self.skills["lightning_bolt"]
        self.strike = self.skills["execution_strike"]
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.add("u1", "a", "red")
        self.add("e1", "b", "blue")
        self.add("e2", "c", "blue")

    def add(self, uid: str, cell: str, side: str) -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def modifiers(self):
        return [e for e in self.state.journal if e.op == "modifier"]


class TestIncomingSkill(ModCase):
    """目标标签改技能参数。用「潮湿 → 雷击 ×1.5」当例子（亡灵已改成不带抗性易伤）。"""

    def test_01_wet_doubles_lightning(self) -> None:
        self.state.units["e1"].add_tag(TagRef("wet"))
        result = actions.use_skill(self.state, "u1", self.bolt, "b", book=self.book)
        self.assertTrue(result, result.reason)
        self.assertEqual(self.state.units["e1"].damage_of("lightning"), 22.5, "15 × 1.5")

        mods = self.modifiers()
        self.assertEqual(len(mods), 1)
        self.assertEqual(mods[0].before, 15)
        self.assertEqual(mods[0].after, 22.5)
        self.assertEqual(mods[0].detail["tag"], "wet")
        self.assertIn("潮湿", mods[0].note)

    def test_02_dry_target_takes_full_damage(self) -> None:
        actions.use_skill(self.state, "u1", self.bolt, "b", book=self.book)
        self.assertEqual(self.state.units["e1"].damage_of("lightning"), 15)
        self.assertEqual(self.modifiers(), [])

    def test_03_when_tag_mismatch(self) -> None:
        # 「潮湿」只对 lightning 生效；断魂一击是 physical
        self.state.units["e1"].add_tag(TagRef("wet"))
        actions.use_skill(self.state, "u1", self.strike, "b", book=self.book)
        self.assertEqual(self.state.units["e1"].damage_of("physical"), 15)
        self.assertEqual(self.modifiers(), [])

    def test_04_skill_data_not_polluted(self) -> None:
        original = self.bolt.effects[0]["amount"]
        self.state.units["e1"].add_tag(TagRef("wet"))
        actions.use_skill(self.state, "u1", self.bolt, "b", book=self.book)  # 打湿的，被 ×1.5
        self.assertEqual(self.bolt.effects[0]["amount"], original, "技能定义不能被改写")

        self.state.units["u1"].ap = 5
        actions.use_skill(self.state, "u1", self.bolt, "c", book=self.book)
        self.assertEqual(self.state.units["e2"].damage_of("lightning"), 15, "同一个技能打不湿的仍是 15")

    def test_05_priority_order(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="weak_fire",
                label="火焰易伤",
                priority=5,
                hooks={"on_incoming_skill": [{"op": "param_mul", "field": "amount", "value": 2}]},
            )
        )
        book.add(
            TagDef(
                id="blessing",
                label="祝福",
                priority=20,
                hooks={"on_incoming_skill": [{"op": "param_add", "field": "amount", "value": 3}]},
            )
        )
        target = self.state.units["e1"]
        target.add_tag(TagRef("weak_fire"))
        target.add_tag(TagRef("blessing"))

        skill = attack_skill([{"op": "damage_add", "type": "fire", "amount": 20}], tags=("fire",))
        actions.use_skill(self.state, "u1", skill, "b", book=book)
        # priority 5 先（×2 = 40），priority 20 后（+3 = 43）
        self.assertEqual(target.damage_of("fire"), 43)
        mods = self.modifiers()
        self.assertEqual([m.detail["tag"] for m in mods], ["weak_fire", "blessing"])

    def test_06_when_two_keys_rejected(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="bad",
                label="坏标签",
                hooks={
                    "on_incoming_skill": [
                        {
                            "op": "param_mul",
                            "field": "amount",
                            "value": 0.5,
                            "when": {"skill_tag": "fire", "target_has": "undead"},
                        }
                    ]
                },
            )
        )
        self.state.units["e1"].add_tag(TagRef("bad"))
        with self.assertRaises(ModifierError):
            actions.use_skill(self.state, "u1", self.flame, "b", book=book)

    def test_07_unknown_when_key(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="bad",
                hooks={
                    "on_incoming_skill": [
                        {"op": "param_add", "field": "amount", "value": 1, "when": {"moon_phase": "full"}}
                    ]
                },
            )
        )
        self.state.units["e1"].add_tag(TagRef("bad"))
        with self.assertRaises(ModifierError):
            actions.use_skill(self.state, "u1", self.flame, "b", book=book)

    def test_08_unknown_runner(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="bad",
                hooks={"on_incoming_skill": [{"op": "run", "run": "not_registered"}]},
            )
        )
        self.state.units["e1"].add_tag(TagRef("bad"))
        with self.assertRaises(ModifierError):
            actions.use_skill(self.state, "u1", self.flame, "b", book=book)

    def test_09_param_set(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="fix",
                hooks={"on_incoming_skill": [{"op": "param_set", "field": "amount", "value": 7}]},
            )
        )
        self.state.units["e1"].add_tag(TagRef("fix"))
        actions.use_skill(self.state, "u1", self.flame, "b", book=book)
        self.assertEqual(self.state.units["e1"].damage_of("fire"), 7)

    def test_10_missing_field_is_silent(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="odd",
                hooks={"on_incoming_skill": [{"op": "param_add", "field": "duration", "value": 5}]},
            )
        )
        self.state.units["e1"].add_tag(TagRef("odd"))
        result = actions.use_skill(self.state, "u1", self.flame, "b", book=book)
        self.assertTrue(result, result.reason)
        self.assertEqual(self.state.units["e1"].damage_of("fire"), 20, "字段不存在就跳过")
        self.assertEqual(self.modifiers(), [], "跳过的修正不写日志")

    def test_11_non_numeric_field_rejected(self) -> None:
        book = TagBook()
        book.add(
            TagDef(
                id="odd",
                hooks={"on_incoming_skill": [{"op": "param_add", "field": "text", "value": 1}]},
            )
        )
        self.state.units["e1"].add_tag(TagRef("odd"))
        skill = attack_skill([{"op": "log", "text": "hi"}])
        with self.assertRaises(ModifierError):
            actions.use_skill(self.state, "u1", skill, "b", book=book)

    def test_12_only_target_is_affected(self) -> None:
        e2 = self.state.units["e2"]
        self.state.units["e1"].add_tag(TagRef("wet"))
        actions.use_skill(self.state, "u1", self.bolt, "b", book=self.book)
        self.assertEqual(self.state.units["e1"].damage_of("lightning"), 22.5)
        self.assertEqual(e2.damage_of("lightning"), 0, "没被打的人不受影响")
        self.assertEqual(self.state.units["u1"].damage_of("lightning"), 0, "施法者自己不受影响")


class TestCollection(ModCase):
    def test_13_collect_sorted_and_skips_missing(self) -> None:
        target = self.state.units["e1"]
        target.add_tag(TagRef("cursed"))  # 没有定义
        target.add_tag(TagRef("wet"))  # 有定义、有钩子
        ctx_skill = self.flame
        from engine.effects import EffectContext

        ctx = EffectContext(
            state=self.state,
            target_cell="b",
            caster=self.state.units["u1"],
            target_unit=target,
            skill=ctx_skill,
            book=self.book,
        )
        hooks = collect_modifiers(ctx)
        self.assertEqual([h.tag_id for h in hooks], ["wet"], "未定义的标签被跳过")
        self.assertNotIn("undead", [h.tag_id for h in hooks], "亡灵现在不带任何修正")

        ctx.book = None
        self.assertEqual(collect_modifiers(ctx), [], "没有 book 就不做修正")

    def test_14_apply_without_hooks_returns_original(self) -> None:
        from engine.effects import EffectContext

        ctx = EffectContext(state=self.state, target_cell="b")
        effect = {"op": "damage_add", "type": "fire", "amount": 20}
        self.assertIs(apply_modifiers(ctx, effect, []), effect, "没有修正时应原样返回")


if __name__ == "__main__":
    unittest.main(verbosity=2)
