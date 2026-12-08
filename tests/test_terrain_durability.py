"""地块作为"耐久单位"的数据验收（板块一）。

对应 HANDOFF §7.9 第 3 步：
- `fire_body` 标签：火 ×0（免疫）、冰 ×2.0、土(physical) ×1.0
- 地块模板 `resist: 40`（耐久，占位值）
- 熔岩被冰打坏 → `on_death` 召唤瓦砾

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

from engine import actions  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.tags import load_tags  # noqa: E402
from engine.unit import Unit, load_template, load_templates  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_DIR = ROOT / "data" / "units"
TAG_DIR = ROOT / "data" / "tags"
SKILL_DIR = ROOT / "data" / "skills"


def area_skill(*, dtype: str, amount: float, radius: float = 2.0,
               skill_id: str = "probe") -> Skill:
    return Skill.from_dict({
        "id": skill_id, "name": skill_id, "ap_cost": 1,
        "target_kinds": ["other", "empty"], "range": 1,
        "effects": [{"op": "area", "radius": radius, "effects": [
            {"op": "damage_add", "type": dtype, "amount": amount},
            {"op": "death_check", "rule": "execution"},
        ]}],
    })


class TerrainCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.templates = load_templates(TPL_DIR)
        self.book = load_tags(TAG_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        # 施法者站在 a，目标地块放在 b（相距 1.0 米）
        self.caster = Unit.from_template(self.templates["skeleton"], "caster", side="red", cell="a")
        self.state.place(self.caster, "a")
        self.caster.ap = 20

    def put_terrain(self, template_id: str, cell: str = "b", uid: str = "terrain1") -> Unit:
        tpl = self.templates[template_id]
        unit = Unit.from_template(tpl, uid, side="neutral", cell=cell)
        unit.pos = None          # 用格心
        self.state.place(unit, cell)
        return unit

    def cast(self, skill: Skill, cell: str = "b", seed: int = 4):
        return actions.use_skill(
            self.state, "caster", skill, cell,
            rng=random.Random(seed), book=self.book, templates=self.templates,
        )


class TestFireBody(TerrainCase):
    def test_01_fire_lava_is_immune(self) -> None:
        lava = self.put_terrain("lava_field")

        result = self.cast(area_skill(dtype="fire", amount=20), "b")

        self.assertTrue(result, result.reason)
        self.assertAlmostEqual(lava.damage_of("fire"), 0.0, places=3,
                               msg="火焰之躯：火伤害 ×0")

    def test_02_frost_hurts_lava_double(self) -> None:
        lava = self.put_terrain("lava_field")

        self.cast(area_skill(dtype="frost", amount=10), "b")

        # 探测技能没写 reach → 不衰减：10 × 2.0（冰克制）= 20
        self.assertAlmostEqual(lava.damage_of("frost"), 20.0, places=2)

    def test_03_physical_is_neutral(self) -> None:
        lava = self.put_terrain("lava_field")

        self.cast(area_skill(dtype="physical", amount=10), "b")

        self.assertAlmostEqual(lava.damage_of("physical"), 10.0, places=2)

    def test_04_fire_still_hurts_normal_terrain(self) -> None:
        # 泥沼没有火焰之躯：火照打
        mud = self.put_terrain("mud_field")

        self.cast(area_skill(dtype="fire", amount=10), "b")

        self.assertGreater(mud.damage_of("fire"), 0)


class TestTerrainDeath(TerrainCase):
    def test_01_lava_dies_and_leaves_rubble(self) -> None:
        lava = self.put_terrain("lava_field", "b", uid="lava1")
        lava.add_damage("frost", 400)       # 已经快碎了

        self.cast(area_skill(dtype="frost", amount=20), "b")

        self.assertNotIn("lava1", self.state.units, "熔岩应当被毁坏")
        spawned = [u for u in self.state.units.values() if u.template_id == "rough_tile"]
        self.assertEqual(len(spawned), 1, "on_death 应该留下一片难行地面（瓦砾）")
        self.assertEqual(spawned[0].cell, "b", "瓦砾出现在原地")

    def test_02_terrain_with_durability_survives_a_scratch(self) -> None:
        mud = self.put_terrain("mud_field")

        self.cast(area_skill(dtype="physical", amount=3), "b")

        self.assertIn("terrain1", self.state.units, "抗性 40 + 3 点伤害不该直接碎")
        self.assertTrue(mud.standing)


if __name__ == "__main__":
    unittest.main()


class TestConditionalDeath(TerrainCase):
    """2026-12-08：`on_death` 支持 `when`（按"最后一次实际掉血的伤害类型"）。"""

    def spawn_of(self, template_id: str) -> list:
        return [u for u in self.state.units.values() if u.template_id == template_id]

    def test_01_snow_killed_by_fire_leaves_rough(self) -> None:
        self.put_terrain("snow_tile")

        self.cast(area_skill(dtype="fire", amount=500, radius=0.6), "b")

        self.assertNotIn("terrain1", self.state.units, "积雪本身被毁坏")
        self.assertEqual(len(self.spawn_of("rough_tile")), 1, "被火烧化 → 难行地面")

    def test_02_snow_killed_by_physical_vanishes(self) -> None:
        self.put_terrain("snow_tile")

        self.cast(area_skill(dtype="physical", amount=500, radius=0.6), "b")

        self.assertNotIn("terrain1", self.state.units, "被砸碎 → 什么都不留")
        self.assertEqual(self.spawn_of("rough_tile"), [])

    def test_03_flammable_killed_by_fire_becomes_fire_tile(self) -> None:
        self.put_terrain("flammable_tile")

        self.cast(area_skill(dtype="fire", amount=500, radius=0.6), "b")

        self.assertNotIn("terrain1", self.state.units)
        self.assertEqual(len(self.spawn_of("fire_tile")), 1, "被火点着 → 着火地面")

    def test_04_flammable_killed_by_frost_vanishes(self) -> None:
        self.put_terrain("flammable_tile")

        self.cast(area_skill(dtype="frost", amount=500, radius=0.6), "b")

        self.assertNotIn("terrain1", self.state.units)
        self.assertEqual(self.spawn_of("fire_tile"), [], "不是被火烧的，不该点着")

    def test_05_fire_tile_vanishes_on_any_death(self) -> None:
        self.put_terrain("fire_tile")

        self.cast(area_skill(dtype="frost", amount=500, radius=0.6), "b")

        self.assertNotIn("terrain1", self.state.units)
        self.assertEqual(self.spawn_of("rough_tile"), [], "着火地面被打坏就消失")

    def test_06_last_damage_type_only_tracks_real_damage(self) -> None:
        lava = self.put_terrain("lava_field")

        self.cast(area_skill(dtype="fire", amount=20), "b")   # 火 ×0，没有真的掉血

        self.assertEqual(lava.last_damage_type, "", "0 伤害不该算作死因")
