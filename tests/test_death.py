"""`on_death` 与统一死亡出口 `kill()` 的验收测试。

2026-12-08 定：战斗员的"失去战斗能力"和地块的"毁坏"走同一个出口——
先跑 `on_death`（可 summon / 上标签 / 打伤害），再处理遗体。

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

from engine import actions, death, turn  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.skill import Skill, load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Stat, Unit, load_template, load_templates  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_DIR = ROOT / "data" / "units"
TPL_FILE = TPL_DIR / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"


class DeathCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.templates = load_templates(TPL_DIR)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def add_zone(self, uid: str, cell: str) -> Unit:
        zone = Unit(
            id=uid, name=uid, kind="zone", side="neutral", cell=cell,
            initiative=Stat(3), ap=3.0,
        )
        self.state.place(zone, cell)
        return zone

    def ops(self) -> list[str]:
        return [e.op for e in self.state.journal]


class TestCombatantDeath(DeathCase):
    def test_01_without_on_death_behaves_as_before(self) -> None:
        death.kill(self.state, self.u1)

        self.assertFalse(self.u1.standing)
        self.assertIsNone(self.u1.cell)
        self.assertIn("incapacitate", self.ops())

    def test_02_on_death_runs_before_disposal(self) -> None:
        self.u1.on_death = [
            {"op": "summon", "template": "skeleton", "at": "caster_cell", "side": "red"}
        ]

        death.kill(self.state, self.u1, templates=self.templates)

        self.assertFalse(self.u1.standing, "召唤之后原单位仍然要失能")
        spawned = [u for uid, u in self.state.units.items() if uid.startswith("summon")]
        self.assertEqual(len(spawned), 1, "on_death 里的 summon 要真的生成单位")

    def test_03_idempotent(self) -> None:
        self.u1.on_death = [{"op": "log", "text": "我死了一次"}]
        death.kill(self.state, self.u1)
        first = self.ops().count("log")

        death.kill(self.state, self.u1)          # 已经死了

        self.assertEqual(self.ops().count("log"), first, "不该重复触发 on_death")

    def test_04_on_death_can_remove_itself(self) -> None:
        self.u1.on_death = [{"op": "despawn", "target": "caster"}]

        death.kill(self.state, self.u1, templates=self.templates)

        self.assertNotIn("u1", self.state.units)


class TestTerrainDeath(DeathCase):
    def test_01_terrain_is_despawned_not_incapacitated(self) -> None:
        zone = self.add_zone("lava1", "b")

        death.kill(self.state, zone)

        self.assertNotIn("lava1", self.state.units, "地块毁坏应该彻底移除")
        self.assertIn("despawn", self.ops())

    def test_02_terrain_death_cleans_turn_order(self) -> None:
        zone = self.add_zone("lava1", "b")
        self.state.turn_order = ["u1", "lava1"]
        self.state.turn_index = 0

        death.kill(self.state, zone)

        self.assertEqual(self.state.turn_order, ["u1"])

    def test_03_terrain_on_death_summons_successor(self) -> None:
        zone = self.add_zone("oil1", "b")
        zone.on_death = [
            {"op": "summon", "template": "skeleton", "at": "caster_cell", "side": "neutral"}
        ]

        death.kill(self.state, zone, templates=self.templates)

        self.assertNotIn("oil1", self.state.units)
        spawned = [u for uid, u in self.state.units.items() if uid.startswith("summon")]
        self.assertEqual(len(spawned), 1, "毁坏后应该留下继任者")
        self.assertEqual(spawned[0].cell, "b", "继任者出现在原地")


class TestDeathCheckIntegration(DeathCase):
    def test_01_death_check_goes_through_kill(self) -> None:
        # 抗性 0 + 大量积累 → 斩杀概率 100%；on_death 应该被触发
        enemy = self.add("e1", "b", "blue")
        enemy.resist = Stat(0.0)
        enemy.add_damage("physical", 300)
        enemy.on_death = [{"op": "log", "text": "倒下了"}]

        skill = Skill.from_dict({
            "id": "probe", "name": "测试", "ap_cost": 0,
            "target_kinds": ["other"], "range": 1,
            "effects": [
                {"op": "damage_add", "type": "physical", "amount": 1},
                {"op": "death_check", "rule": "execution"},
            ],
        })
        result = actions.use_skill(self.state, "u1", skill, "b", rng=random.Random(3))

        self.assertTrue(result, result.reason)
        self.assertFalse(enemy.standing)
        self.assertTrue(any(e.op == "log" and "倒下" in e.note for e in self.state.journal.entries))
        self.assertIn("incapacitate", self.ops())


if __name__ == "__main__":
    unittest.main()
