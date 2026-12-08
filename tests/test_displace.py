"""推 / 拉（`displace` op + `actions.displace_to`）的验收测试。

2026-12-08 定：位移抗性 `displace_resist`（0–100）**缩放距离**，
100 = 纹丝不动（地块就是这个）；被挡时滑动避让；不扣行动力；移动会触发进入光环。

跑：
    cd E:\\Games\\board-game
    python -B -m unittest discover -s tests -t . -q
"""

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.geometry import unit_xy  # noqa: E402
from engine.skill import Skill  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.unit import Stat, Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"


def push_skill(distance: float = 2.0, mode: str = "push") -> Skill:
    return Skill.from_dict({
        "id": "shove", "name": "推击", "ap_cost": 1,
        "target_kinds": ["other"], "range": 1,
        "effects": [{"op": "displace", "mode": mode, "distance": distance}],
    })


def pull_area_skill(distance: float = 1.0, radius: float = 3.0) -> Skill:
    return Skill.from_dict({
        "id": "vortex", "name": "引力", "ap_cost": 2,
        "target_kinds": ["other"], "range": 2,
        "effects": [{"op": "area", "radius": radius, "effects": [
            {"op": "displace", "mode": "pull", "distance": distance},
        ]}],
    })


class DisplaceCase(unittest.TestCase):
    """格心：a(0.5,0.3) b(1.5,0.3) c(0.5,1.0) d(1.5,1.0) e(2.6,0.65)。"""

    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.state = GameState(board=self.board)
        self.state.round_no = 1
        self.u1 = self.add("u1", "a", "red")

    def add(self, uid: str, cell: str, side: str = "red") -> Unit:
        unit = Unit.from_template(self.tpl, uid, side=side, cell=cell)
        self.state.place(unit, cell)
        return unit

    def xy(self, unit: Unit) -> tuple[float, float] | None:
        return unit_xy(self.state.board, unit)


class TestPush(DisplaceCase):
    def test_01_pushes_away_by_distance(self) -> None:
        enemy = self.add("e1", "b", "blue")
        before = self.xy(enemy)

        # 用 1.0 米：test_map 的包围盒右边界在 2.9 米（b 在 1.5，再远就被夹取）
        result = actions.use_skill(self.state, "u1", push_skill(1.0), "b")

        self.assertTrue(result, result.reason)
        after = self.xy(enemy)
        self.assertAlmostEqual(math.dist(before, after), 1.0, places=2)

    def test_02_resist_scales_distance(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.displace_resist = Stat(50.0)
        before = self.xy(enemy)

        actions.use_skill(self.state, "u1", push_skill(2.0), "b")

        self.assertAlmostEqual(math.dist(before, self.xy(enemy)), 1.0, places=2)

    def test_03_full_resist_means_immovable(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.displace_resist = Stat(100.0)
        before = self.xy(enemy)

        actions.use_skill(self.state, "u1", push_skill(2.0), "b")

        self.assertEqual(self.xy(enemy), before, "100% 抗性 = 纹丝不动")
        self.assertTrue(
            any("纹丝不动" in e.note for e in self.state.journal.entries),
            "要说清楚为什么没动",
        )

    def test_04_does_not_cost_ap(self) -> None:
        enemy = self.add("e1", "b", "blue")
        ap_before = enemy.ap

        actions.use_skill(self.state, "u1", push_skill(2.0), "b")

        self.assertEqual(enemy.ap, ap_before, "被推的人不付行动力")
        self.assertLess(self.u1.ap, 5, "施法者要付技能费")

    def test_05_blocked_target_slides(self) -> None:
        enemy = self.add("e1", "b", "blue")
        wall = self.add("u2", "d", "red")      # d 的格心 (1.5,1.0)，在 b 后面
        wall.pos = (2.9, 0.3)                  # 挡在正后方
        before = self.xy(enemy)

        actions.use_skill(self.state, "u1", push_skill(2.5), "b")

        after = self.xy(enemy)
        moved = math.dist(before, after)
        self.assertGreater(moved, 0, "应该能推一点")
        self.assertLess(moved, 2.5, "被挡住就少走")
        self.assertGreaterEqual(
            math.dist(after, self.xy(wall)),
            actions.MIN_UNIT_GAP - 1e-6,
            "不能和挡路的人重叠",
        )

    def test_06_clamped_inside_board(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.pos = (2.8, 0.3)

        actions.use_skill(self.state, "u1", push_skill(5.0), "b")

        x, _ = self.xy(enemy)
        self.assertLessEqual(x, self.board.bounds()[2] / 100.0 + 1e-6, "不该被推出棋盘")


class TestPullArea(DisplaceCase):
    def test_01_everyone_moves_toward_center(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.pos = (2.4, 0.3)
        center = (1.5, 0.3)          # b 的格心
        before_enemy = math.dist(self.xy(enemy), center)
        before_self = math.dist(self.xy(self.u1), center)

        result = actions.use_skill(self.state, "u1", pull_area_skill(1.0), "b")

        self.assertTrue(result, result.reason)
        self.assertLess(math.dist(self.xy(enemy), center), before_enemy)
        self.assertLess(math.dist(self.xy(self.u1), center), before_self)

    def test_02_pull_keeps_min_gap(self) -> None:
        enemy = self.add("e1", "b", "blue")
        enemy.pos = (2.4, 0.3)

        actions.use_skill(self.state, "u1", pull_area_skill(1.0), "b")

        gap = math.dist(self.xy(self.u1), self.xy(enemy))
        self.assertGreaterEqual(gap, actions.MIN_UNIT_GAP - 1e-6)

    def test_03_terrain_is_not_moved(self) -> None:
        zone = Unit(id="lava1", name="lava1", kind="zone", side="neutral", cell="c",
                    initiative=Stat(3), ap=3.0, displace_resist=Stat(100.0))
        self.state.place(zone, "c")
        enemy = self.add("e1", "b", "blue")
        before_zone = zone.pos

        actions.use_skill(self.state, "u1", pull_area_skill(1.0, radius=4.0), "b")

        self.assertEqual(zone.pos, before_zone, "地块位移抗性 100%，不动")


class TestDisplaceAura(DisplaceCase):
    def test_01_pushed_into_aura_gets_tag(self) -> None:
        from engine.unit import Aura

        zone = Unit(
            id="mud1", name="泥沼", kind="zone", side="neutral", cell="e",
            initiative=Stat(1), ap=3.0, displace_resist=Stat(100.0),
            auras=[Aura(radius=0.8, label="泥沼", effects=[
                {"op": "tag_add", "tag": "slowed", "duration": 2, "refresh": True},
            ])],
        )
        self.state.place(zone, "e")
        # 把光环挪到 +x 方向上，正好在推击的落点上（b 格心 + 2 米 = 3.5）
        zone.pos = (3.5, 0.3)
        enemy = self.add("e1", "b", "blue")
        self.assertFalse(enemy.has_tag("slowed"))

        actions.use_skill(self.state, "u1", push_skill(2.0), "b")

        self.assertTrue(enemy.has_tag("slowed"), "被推进光环应该立刻上标签")
