r"""ai.py 的验收测试：敌我规则、选招、走位、越权调用。

跑：
    cd E:\Games\board-game
    python -B -m unittest discover -s tests -t . -q
"""

import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import ai  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.skill import load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Unit, load_template, load_templates  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
ZONE_FILE = ROOT / "data" / "units" / "mud_field.json"
TPL_DIR = ROOT / "data" / "units"
SKILL_DIR = ROOT / "data" / "skills"


class AiCase(unittest.TestCase):
    """棋盘：a(0.5,0.3) b(1.5,0.3) c(0.5,1.0) d(1.5,1.0) e(2.6,0.65) f(2.6,1.5)，

    a–b 相邻且相距 1.0 米；a–e 隔 3 格（"格"闸门打得开、米数闸门也能开）。
    """

    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str) -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def add_zone(self, zid: str, cell: str) -> Unit:
        tpl = load_template(ZONE_FILE)
        unit = Unit.from_template(tpl, zid, side="neutral", cell=cell)
        self.state.place(unit, cell)
        return unit


class TestOwnership(AiCase):
    def test_01_player_side_is_not_ai(self) -> None:
        self.assertFalse(ai.is_ai_controlled(self.u1))

    def test_02_other_sides_are_ai(self) -> None:
        self.assertTrue(ai.is_ai_controlled(self.add("b1", "b", "blue")))
        self.assertTrue(ai.is_ai_controlled(self.add("g1", "c", "green")))

    def test_03_zone_is_never_ai(self) -> None:
        self.assertFalse(ai.is_ai_controlled(self.add_zone("z1", "b")))


class TestHostility(AiCase):
    def test_01_different_side_is_hostile(self) -> None:
        self.add("b1", "b", "blue")
        self.add("g1", "c", "green")
        ids = {u.id for u in ai.enemies_of(self.state, self.u1)}
        self.assertEqual(ids, {"b1", "g1"})

    def test_02_same_side_is_not_hostile(self) -> None:
        self.add("u2", "b", "red")
        self.assertEqual(ai.enemies_of(self.state, self.u1), [])

    def test_03_neutral_is_ignored(self) -> None:
        self.add_zone("z1", "b")
        self.assertEqual(ai.enemies_of(self.state, self.u1), [])

    def test_04_green_fights_red_and_blue(self) -> None:
        # 三方混战：green 眼里 red 和 blue 都是敌人
        self.add("b1", "b", "blue")
        g1 = self.add("g1", "c", "green")
        ids = {u.id for u in ai.enemies_of(self.state, g1)}
        self.assertEqual(ids, {"u1", "b1"})

    def test_05_nearest_enemy_by_meters(self) -> None:
        self.add("e_far", "e", "blue")
        near = self.add("e_near", "b", "blue")
        self.assertIs(ai.nearest_enemy(self.state, self.u1), near)


class TestPickShot(AiCase):
    def test_01_picks_skill_when_in_range(self) -> None:
        self.add("b1", "b", "blue")
        shot = ai.pick_shot(self.state, self.u1, self.skills)
        self.assertIsNotNone(shot)
        self.assertEqual(shot.skill.id, "execution_strike")
        self.assertAlmostEqual(shot.damage, 15.0, places=2)

    def test_02_none_when_cell_gate_blocks(self) -> None:
        # e 离 a 只有 2.1 米，但隔 3 格 → 射程的"格"闸门过不去（D8）
        self.add("b1", "e", "blue")
        self.assertIsNone(ai.pick_shot(self.state, self.u1, self.skills))

    def test_03_none_when_no_enemy(self) -> None:
        self.add_zone("z1", "b")
        self.assertIsNone(ai.pick_shot(self.state, self.u1, self.skills))

    def test_04_ignores_undamaging_skill(self) -> None:
        self.u1.skill_ids = ["self_mend"]
        self.add("b1", "b", "blue")
        self.assertIsNone(ai.pick_shot(self.state, self.u1, self.skills))


class TestTakeTurn(AiCase):
    def setUp(self) -> None:
        super().setUp()
        self.aiu = self.add("b1", "b", "blue")  # 敌人：u1（red，在 a）

    def test_01_attacks_enemy_in_range(self) -> None:
        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(7))
        self.assertTrue(lines)
        self.assertIn("断魂一击", lines[0])
        # 打死与否由斩杀判定决定，但伤害/离场至少发生了一样
        self.assertTrue(self.u1.total_damage(None) > 0 or not self.u1.standing)
        self.assertLess(self.aiu.ap, 5, "出手要扣行动力")

    def test_02_moves_closer_when_out_of_range(self) -> None:
        self.state.move_unit("u1", "f")
        before = ai.gap_m(self.state, self.aiu, self.u1)
        ap_before = self.aiu.ap
        ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(7))
        after = ai.gap_m(self.state, self.aiu, self.u1)
        self.assertLess(after, before, "应该往敌人方向走")
        self.assertLess(self.aiu.ap, ap_before, "走路要扣行动力")

    def test_03_says_why_it_cannot_shoot(self) -> None:
        # 米数够了（0.9 米），但目标隔了好几格 → 打不出去，必须说出来
        self.state.move_unit("u1", "e")
        self.aiu.pos = (1.7, 0.65)  # 连续坐标贴着 e，但 cell 还是 b
        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(7))
        self.assertTrue(any("格" in line for line in lines), lines)

    def test_04_no_enemy_stands_still(self) -> None:
        state = GameState(board=self.board)
        tpl = load_template(TPL_FILE)
        solo = Unit.from_template(tpl, "b9", side="blue", cell="b")
        state.place(solo, "b")
        lines = ai.take_turn(state, solo, self.skills)
        self.assertTrue(any("没看到敌人" in line for line in lines), lines)
        self.assertEqual(solo.pos, None)
        self.assertEqual(solo.ap, solo.ap_max.value)

    def test_05_refuses_player_unit(self) -> None:
        with self.assertRaises(ValueError):
            ai.take_turn(self.state, self.u1, self.skills)

    def test_06_never_exceeds_two_actions(self) -> None:
        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(7))
        self.assertLessEqual(len(lines), 2)
        # 出手 2 次 × 2AP = 4，最多花 4 点；不该出现"打三下"
        self.assertGreaterEqual(self.aiu.ap, 1)


if __name__ == "__main__":
    unittest.main()

class TestSmartAI(unittest.TestCase):
    """2026-12-08：`_score` 改成 伤害×斩杀率；危险时先自保。"""

    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        # AI：蓝方骷髅，站在 a
        self.aiu = Unit.from_template(self.tpl, "ai1", side="blue", cell="a")
        self.state.place(self.aiu, "a")
        self.aiu.skill_ids = ["flame_bolt"]

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def test_01_prefers_kill_over_big_damage(self) -> None:
        # 近处满血（伤害更高、斩杀率低） vs 远处残血（伤害略低、斩杀率高）
        healthy = self.add("healthy", "b", "red")
        dying = self.add("dying", "d", "red")
        dying.pos = (6.5, 0.3)              # 6 米外：火焰箭衰减到 19.4
        dying.add_damage("physical", 100)    # 残血：斩杀率约 60%

        shot = ai.pick_shot(self.state, self.aiu, self.skills)

        self.assertIsNotNone(shot)
        self.assertEqual(shot.target.id, "dying", "伤害×斩杀率之后应该优先补刀")

    def test_02_heals_itself_when_in_danger(self) -> None:
        self.add("enemy", "b", "red")
        self.aiu.skill_ids = ["flame_bolt", "heal_wounds"]
        self.aiu.add_damage("physical", 60)   # 抗性 50 → 失能概率约 25%

        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(3))

        self.assertTrue(any("治疗术" in line for line in lines), lines)
        self.assertLess(self.aiu.total_damage(None), 60, "治疗应该真的减伤")

    def test_03_does_not_heal_when_safe(self) -> None:
        self.add("enemy", "b", "red")
        self.aiu.skill_ids = ["flame_bolt", "heal_wounds"]

        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(3))

        self.assertFalse(any("治疗术" in line for line in lines), lines)
        self.assertTrue(any("火焰箭" in line for line in lines), lines)

    def test_04_shields_when_in_danger(self) -> None:
        self.add("enemy", "b", "red")
        self.aiu.skill_ids = ["flame_bolt", "shield_wall"]
        self.aiu.add_damage("physical", 60)

        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(3))

        self.assertTrue(any("盾墙" in line for line in lines), lines)
        self.assertTrue(self.aiu.has_tag("armored"))

    def test_05_does_not_shield_twice(self) -> None:
        self.add("enemy", "b", "red")
        self.aiu.skill_ids = ["flame_bolt", "shield_wall"]
        self.aiu.add_damage("physical", 60)
        from engine.actions import use_skill
        use_skill(self.state, "ai1", self.skills["shield_wall"], "a")

        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(3))

        self.assertFalse(any("盾墙" in line for line in lines), "已经挂过护甲，不该再放")

class TestAIExtended(unittest.TestCase):
    """2026-12-08：AI 会用范围技能、会召唤。"""

    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.templates = load_templates(TPL_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.aiu = Unit.from_template(self.tpl, "ai1", side="blue", cell="a")
        self.state.place(self.aiu, "a")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def test_01_damage_profile_sees_nested_area(self) -> None:
        base, radius = ai.damage_profile(self.skills["frost_burst"])
        self.assertAlmostEqual(base, 16.0, places=3)
        self.assertAlmostEqual(radius, 2.0, places=3)

    def test_02_damage_profile_of_single_target_skill(self) -> None:
        base, radius = ai.damage_profile(self.skills["flame_bolt"])
        self.assertAlmostEqual(base, 20.0, places=3)
        self.assertEqual(radius, 0.0)

    def test_03_area_skill_is_not_a_single_target_shot(self) -> None:
        self.aiu.skill_ids = ["frost_burst"]
        self.add("enemy", "b", "red")
        # 范围技能不该出现在单体候选里（它的伤害不在顶层）
        self.assertIsNone(ai.pick_shot(self.state, self.aiu, self.skills))

    def test_04_picks_area_covering_two_enemies(self) -> None:
        self.aiu.skill_ids = ["frost_burst"]
        self.add("e1", "b", "red")
        self.add("e2", "c", "red")

        area = ai.pick_area(self.state, self.aiu, self.skills)

        self.assertIsNotNone(area)
        self.assertEqual(area.skill.id, "frost_burst")
        self.assertGreater(len(area.hits), 1, "应该能圈到两个敌人")
        self.assertGreater(area.score, 0)

    def test_05_does_not_area_cast_into_own_side(self) -> None:
        self.aiu.skill_ids = ["frost_burst"]
        # 只有一个友军在圈里，敌人都在很远的地方（打不到）
        ally = self.add("ally", "b", "blue")
        area = ai.pick_area(self.state, self.aiu, self.skills)
        self.assertTrue(area is None or area.score <= 0, "误伤友军应当是负收益")

    def test_06_take_turn_uses_area_skill(self) -> None:
        self.aiu.skill_ids = ["frost_burst"]
        self.add("e1", "b", "red")
        self.add("e2", "c", "red")

        lines = ai.take_turn(self.state, self.aiu, self.skills, rng=random.Random(3))

        self.assertTrue(any("冰爆" in line for line in lines), lines)

    def test_07_summons_when_there_is_no_shot(self) -> None:
        self.aiu.skill_ids = ["raise_dead"]
        self.aiu.ap = 5.0
        before = len(self.state.units)

        lines = ai.take_turn(
            self.state, self.aiu, self.skills, templates=self.templates
        )

        self.assertEqual(len(self.state.units), before + 1, "应该召唤出一个单位")
        self.assertTrue(any("亡者复生" in line for line in lines), lines)

    def test_08_does_not_summon_if_it_costs_the_only_attack(self) -> None:
        # 有敌人可打、AP 只够"召唤 + 一点点"，不该召唤
        self.aiu.skill_ids = ["raise_dead", "flame_bolt"]
        self.aiu.ap = 4.0            # 召唤 3 + 攻击 2 = 5 > 4
        self.add("enemy", "b", "red")
        before = len(self.state.units)

        lines = ai.take_turn(
            self.state, self.aiu, self.skills, templates=self.templates
        )

        self.assertEqual(len(self.state.units), before, "不该召唤")
        self.assertTrue(any("火焰箭" in line for line in lines), lines)

    def test_09_does_not_summon_when_not_outnumbered(self) -> None:
        # 1 打 1、AP 够召唤+攻击：不召唤，把 AP 花在输出上
        self.aiu.skill_ids = ["raise_dead", "flame_bolt"]
        self.aiu.ap = 5.0
        self.add("enemy", "b", "red")
        before = len(self.state.units)

        lines = ai.take_turn(
            self.state, self.aiu, self.skills, templates=self.templates
        )

        self.assertEqual(len(self.state.units), before, "不占劣势就不该召唤")
        self.assertFalse(any("亡者复生" in line for line in lines), lines)
