"""区域单位的回合：进行动顺序、整片共用一个槽、结算范围效果。

2026-12-08 改的规则（HANDOFF §3 / §7.8）：地块单位不再是"每轮开场统一跑一遍"，
而是和战斗员一起排队；同 `patch` 的成员共用一个行动槽。

跑：
    cd E:\\Games\\board-game
    python -B -m unittest discover -s tests -t . -q
"""

import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions, auras, summon, turn  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Aura, Stat, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"


def make_zone(uid: str, cell: str, *, patch: str, initiative: float,
              radius: float = 1.0, effects=None) -> Unit:
    return Unit(
        id=uid,
        name=uid,
        kind="zone",
        side="neutral",
        cell=cell,
        initiative=Stat(initiative),
        auras=[Aura(radius=radius, effects=list(effects or []), label=uid)],
        patch=patch,
        ap=5.0,
    )


class ZoneTurnCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = Unit.from_template(self.tpl, "u1", side="red", cell="a")
        self.u1.initiative = Stat(10)
        self.state.place(self.u1, "a")

    def add_zone(self, *args, **kwargs) -> Unit:
        zone = make_zone(*args, **kwargs)
        self.state.place(zone, zone.cell)
        return zone

    def order(self) -> list[str]:
        turn.begin_round(self.state)
        return list(self.state.turn_order)


class TestOrder(ZoneTurnCase):
    def test_01_zones_are_in_turn_order(self) -> None:
        self.add_zone("z1", "b", patch="lava", initiative=5)
        self.assertIn("z1", self.order())

    def test_02_patch_members_are_adjacent(self) -> None:
        # 同片两格 + 另一片两格，先攻交错：同 patch 必须连着
        self.add_zone("a1", "b", patch="lava", initiative=5)
        self.add_zone("b1", "c", patch="mud", initiative=6)
        self.add_zone("a2", "d", patch="lava", initiative=5)
        self.add_zone("b2", "e", patch="mud", initiative=6)

        order = self.order()

        self.assertEqual(order.index("a2"), order.index("a1") + 1)
        self.assertEqual(order.index("b2"), order.index("b1") + 1)

    def test_03_combatant_before_zone_on_tie(self) -> None:
        self.add_zone("z1", "b", patch="lava", initiative=10)
        order = self.order()
        self.assertLess(order.index("u1"), order.index("z1"))

    def test_04_zone_does_not_roll(self) -> None:
        self.add_zone("z1", "b", patch="lava", initiative=3)
        order_a, _ = turn.order_and_rolls(self.state, random.Random(1))
        order_b, _ = turn.order_and_rolls(self.state, random.Random(999))
        # 掷骰只影响战斗员，区域位置由固定先攻决定
        self.assertEqual(
            [i for i in order_a if i.startswith("z")],
            [i for i in order_b if i.startswith("z")],
        )


class TestPatchSlot(ZoneTurnCase):
    def test_01_one_slot_for_whole_patch(self) -> None:
        self.add_zone("t1", "b", patch="lava", initiative=20)
        self.add_zone("t2", "c", patch="lava", initiative=20)
        turn.begin_round(self.state)
        self.assertEqual(turn.current_unit(self.state).id, "t1")

        turn.end_turn(self.state)          # 结算完 t1，同片的 t2 应该被跳过

        nxt = turn.current_unit(self.state)
        self.assertNotEqual(nxt.id if nxt else None, "t2")

    def test_02_take_turn_settles_all_members(self) -> None:
        effects = [{"op": "damage_add", "type": "fire", "amount": 2}]
        self.add_zone("t1", "b", patch="lava", initiative=5, radius=0.5, effects=effects)
        self.add_zone("t2", "c", patch="lava", initiative=5, radius=0.5, effects=effects)
        self.state.move_unit("u1", "b")   # 站到 t1 上

        lines = auras.refresh_auras(self.state, self.state.unit("t1"))

        self.assertTrue(lines, "整片结算应该有结果")
        self.assertAlmostEqual(self.u1.damage_of("fire"), 2.0, places=3)

    def test_03_out_of_radius_untouched(self) -> None:
        effects = [{"op": "damage_add", "type": "fire", "amount": 5}]
        self.add_zone("t1", "e", patch="lava", initiative=5, radius=0.3, effects=effects)

        auras.refresh_auras(self.state, self.state.unit("t1"))

        self.assertAlmostEqual(self.u1.damage_of("fire"), 0.0, places=3)

    def test_04_round_start_does_not_settle_zones(self) -> None:
        # 改规则前区域是每轮开场统一结算；现在必须等它自己的回合
        effects = [{"op": "damage_add", "type": "fire", "amount": 4}]
        self.add_zone("t1", "b", patch="lava", initiative=1, radius=1.2, effects=effects)

        turn.begin_round(self.state)

        self.assertAlmostEqual(self.u1.damage_of("fire"), 0.0, places=3)


class TestVictoryIgnoresZones(ZoneTurnCase):
    def test_01_zone_is_not_a_participant(self) -> None:
        from engine.factions import outcome

        self.add_zone("t1", "b", patch="lava", initiative=5)
        # 只有红方一个战斗员 + 一个中立区域：不该判胜负
        self.assertIsNone(outcome(self.state))


if __name__ == "__main__":
    unittest.main()

class TestCombatantAura(ZoneTurnCase):
    """统一的关键：光环不是地块专属，战斗员也走同一条路。"""

    def give_aura(self, unit: Unit, *, radius: float, effects) -> None:
        unit.auras.append(Aura(radius=radius, effects=list(effects), label="光环测试"))

    def test_01_combatant_aura_pulses_on_its_turn(self) -> None:
        enemy = Unit.from_template(self.tpl, "e1", side="blue", cell="b")
        enemy.initiative = Stat(5)
        self.state.place(enemy, "b")
        self.give_aura(
            self.u1, radius=3.0,
            effects=[{"op": "damage_add", "type": "fire", "amount": 3}],
        )

        turn.begin_round(self.state)
        self.assertEqual(turn.current_unit(self.state).id, "u1")   # 先攻 10
        turn.begin_turn(self.state)

        self.assertAlmostEqual(enemy.damage_of("fire"), 3.0, places=3)

    def test_02_aura_does_not_hit_owner(self) -> None:
        self.give_aura(
            self.u1, radius=5.0,
            effects=[{"op": "damage_add", "type": "fire", "amount": 9}],
        )

        turn.begin_round(self.state)
        turn.begin_turn(self.state)

        self.assertAlmostEqual(self.u1.damage_of("fire"), 0.0, places=3)

    def test_03_no_aura_means_nothing_happens(self) -> None:
        turn.begin_round(self.state)
        turn.begin_turn(self.state)

        self.assertAlmostEqual(self.u1.total_damage(None), 0.0, places=3)

class TestAuraEnter(ZoneTurnCase):
    """你定的语义：**进入光环就上标签**，离开不摘，回合里只续期。"""

    def slowed_aura(self, cell: str, *, radius: float = 0.6, init: float = 1.0):
        return self.add_zone(
            "mud1", cell, patch="mud", initiative=init, radius=radius,
            effects=[{"op": "tag_add", "tag": "slowed", "duration": 2, "refresh": True}],
        )

    def test_01_walking_in_applies_tag_immediately(self) -> None:
        self.slowed_aura("b")
        self.assertFalse(self.u1.has_tag("slowed"))

        actions.move_to(self.state, "u1", 1.4, 0.3)     # 走进半径 0.6 内

        self.assertTrue(self.u1.has_tag("slowed"), "进入光环应立刻上标签")

    def test_02_aura_owner_moving_tags_others(self) -> None:
        self.slowed_aura("b")                            # 光环在 b，半径 0.6
        self.assertFalse(self.u1.has_tag("slowed"))      # a 到 b 是 1.0 米，还没罩着

        actions.move_to(self.state, "mud1", 1.0, 0.3)    # 光环挪到 u1 旁边 0.5 米

        self.assertTrue(self.u1.has_tag("slowed"), "光环移动使别人进入也应当场上标签")

    def test_03_already_inside_does_not_reapply(self) -> None:
        self.slowed_aura("e", radius=1.5)                # 先在远处
        actions.move_to(self.state, "mud1", 0.8, 0.3)    # 挪过来罩住 u1（进入一次）
        self.assertEqual(self.u1.tags["slowed"].stacks, 1)

        actions.move_to(self.state, "u1", 0.6, 0.3)      # 动一下，但还在里面

        self.assertEqual(self.u1.tags["slowed"].stacks, 1, "本来就在里面，不该再上一次")

    def test_04_leaving_keeps_tag_until_timeout(self) -> None:
        self.slowed_aura("b")
        actions.move_to(self.state, "u1", 1.4, 0.3)
        self.assertTrue(self.u1.has_tag("slowed"))

        actions.move_to(self.state, "u1", 0.2, 0.3)      # 走开

        self.assertTrue(self.u1.has_tag("slowed"), "离开不摘标签（靠时限自然到期）")

    def test_05_refresh_does_not_stack(self) -> None:
        self.slowed_aura("b", radius=1.5)
        actions.move_to(self.state, "u1", 0.6, 0.3)

        auras.refresh_auras(self.state, self.state.unit("mud1"))
        auras.refresh_auras(self.state, self.state.unit("mud1"))

        ref = self.u1.tags["slowed"]
        self.assertEqual(ref.stacks, 1, "续期不叠层")
        self.assertEqual(ref.duration, 2, "续期把时限拉回原值")

    def test_06_summoned_into_aura_is_tagged(self) -> None:
        self.slowed_aura("b", radius=1.2)
        summon.spawn(self.state, self.tpl, "b", side="blue", uid="s1")

        self.assertTrue(self.state.unit("s1").has_tag("slowed"), "凭空出现在光环里也算进入")
