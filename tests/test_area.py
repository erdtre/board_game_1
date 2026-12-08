"""范围选择器（`area` op）的验收测试。

2026-12-08 定：落点 = 目标格中心，半径按米；**全打**（含施法者自己、友军、地块）；
伤害衰减沿用"施法者到落点"那一次。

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

from engine import actions, death  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.skill import Skill, check_target, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Stat, Unit, load_template, load_templates  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_DIR = ROOT / "data" / "units"
TPL_FILE = TPL_DIR / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"


class AreaCase(unittest.TestCase):
    """test_map 的格心：a(0.5,0.3) b(1.5,0.3) c(0.5,1.0) d(1.5,1.0) e(2.6,0.65)。"""

    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.templates = load_templates(TPL_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.burst = self.skills["frost_burst"]
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def add_zone(self, uid: str, cell: str, *, resist: float = 40.0) -> Unit:
        zone = Unit(
            id=uid, name=uid, kind="zone", side="neutral", cell=cell,
            initiative=Stat(3), ap=3.0, resist=Stat(resist, minimum=0.0),
        )
        self.state.place(zone, cell)
        return zone

    def cast(self, cell: str = "b", seed: int = 5):
        return actions.use_skill(
            self.state, "u1", self.burst, cell,
            rng=random.Random(seed), templates=self.templates,
        )


class TestAreaTargets(AreaCase):
    def test_01_hits_everything_in_radius_including_self(self) -> None:
        enemy = self.add("e1", "b", "blue")

        result = self.cast("b")

        self.assertTrue(result, result.reason)
        self.assertGreater(self.u1.damage_of("frost"), 0, "施法者自己也在圈里（默认全打）")
        self.assertGreater(enemy.damage_of("frost"), 0)

    def test_02_hits_terrain(self) -> None:
        zone = self.add_zone("lava1", "c")

        self.cast("b")

        self.assertGreater(zone.damage_of("frost"), 0, "地块也是单位，应当被打到")

    def test_03_outside_radius_untouched(self) -> None:
        ally = self.add("ally", "c", "red")      # c(0.5,1.0)，离 a 1.0 米
        probe = Skill.from_dict({
            "id": "probe", "name": "探测", "ap_cost": 0,
            "target_kinds": ["other"], "range": 1,
            "effects": [{"op": "area", "radius": 0.55,
                         "effects": [{"op": "damage_add", "type": "frost", "amount": 5}]}],
        })

        result = actions.use_skill(self.state, "u1", probe, "c")

        self.assertTrue(result, result.reason)
        self.assertGreater(ally.damage_of("frost"), 0, "落点上的人应该挨打")
        self.assertEqual(self.u1.damage_of("frost"), 0.0, "圈外的施法者不该挨打")

    def test_04_empty_cell_target_is_allowed_for_area(self) -> None:
        # 普通单体技能打空地要求相邻；范围技能允许远距离落点
        check = check_target(self.state, "u1", self.burst, "e")
        self.assertTrue(check, check.reason)


class TestAreaKill(AreaCase):
    def test_01_terrain_dies_and_runs_on_death(self) -> None:
        zone = self.add_zone("oil1", "b", resist=0.0)
        zone.add_damage("frost", 400)          # 已积累大量伤害 → 判定必过
        zone.on_death = [
            {"op": "summon", "template": "skeleton", "at": "caster_cell", "side": "neutral"}
        ]

        self.cast("b")

        self.assertNotIn("oil1", self.state.units, "地块应当被毁坏（despawn）")
        spawned = [uid for uid in self.state.units if uid.startswith("summon")]
        self.assertEqual(len(spawned), 1, "on_death 里的继任者要被召唤出来")

    def test_02_combatant_dies_through_the_same_path(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.resist = Stat(0.0)
        enemy.add_damage("frost", 400)

        self.cast("b")

        self.assertFalse(enemy.standing)
        self.assertIn("incapacitate", [e.op for e in self.state.journal])


if __name__ == "__main__":
    unittest.main()
