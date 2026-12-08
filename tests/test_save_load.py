"""存档 / 读档的验收测试。

引擎早就有 `GameState.save()` / `load()`，但一直没人用；2026-12-08 接进界面时
补上这些测试，免得"能存不能读"这种问题留到玩家手上。

跑：
    cd E:\\Games\\board-game
    python -B -m unittest discover -s tests -t . -q
"""

import json
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine.board import load_board  # noqa: E402
from engine.skill import load_skills  # noqa: E402
from engine.state import SAVE_VERSION, GameState, StateError  # noqa: E402
from engine.unit import Unit, load_template  # noqa: E402

MAP_FILE = ROOT / "data" / "maps" / "test_map.json"
TPL_FILE = ROOT / "data" / "units" / "skeleton.json"
SKILL_DIR = ROOT / "data" / "skills"


class SaveLoadCase(unittest.TestCase):
    def setUp(self) -> None:
        self.board = load_board(MAP_FILE)
        self.tpl = load_template(TPL_FILE)
        self.skills = load_skills(SKILL_DIR)
        self.state = GameState(board=self.board)
        self.state.round_no = 2
        r1 = Unit.from_template(self.tpl, "r1", side="red", cell="a")
        b1 = Unit.from_template(self.tpl, "b1", side="blue", cell="b")
        self.state.place(r1, "a")
        self.state.place(b1, "b")
        # 造一个"局中"状态：轮到蓝方、钩子已结算过一次
        self.state.turn_order = ["r1", "b1"]
        self.state.turn_index = 1
        self.state.active_unit_id = "b1"
        self.state.turn_started_for = "b1"
        self.r1 = r1
        self.b1 = b1
        # 不用 tempfile：本机沙箱不允许在 DSH 的临时目录里建子目录/删目录
        # （WinError 5），所以借用工作区里的 save/_test_tmp，跑完删掉。
        self.tmp = ROOT / "save" / "_test_tmp"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        # 故意放到还不存在的子目录里：save() 应该自己建出来
        self.path = self.tmp / "slot" / "q1.json"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSave(SaveLoadCase):
    def test_01_creates_file_and_parent_dir(self) -> None:
        saved = self.state.save(self.path)
        self.assertTrue(saved.is_file())
        self.assertEqual(saved, self.path)

    def test_02_file_is_valid_json_with_version(self) -> None:
        self.state.save(self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], SAVE_VERSION)
        self.assertIn("board", data)
        self.assertEqual(len(data["units"]), 2)

    def test_03_save_is_self_contained(self) -> None:
        # 棋盘必须写进存档：否则换个场景读档就对不上
        self.state.save(self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({c["id"] for c in data["board"]["cells"]}, set(self.board.cells))


class TestLoad(SaveLoadCase):
    def save_and_load(self) -> GameState:
        self.state.save(self.path)
        return GameState.load(self.path)

    def test_01_round_trip_scalars(self) -> None:
        back = self.save_and_load()
        self.assertEqual(back.round_no, 2)
        self.assertEqual(back.turn_index, 1)
        self.assertEqual(back.turn_order, ["r1", "b1"])
        self.assertEqual(back.active_unit_id, "b1")
        self.assertEqual(back.turn_started_for, "b1")

    def test_02_round_trip_units(self) -> None:
        self.r1.add_damage("fire", 12)
        back = self.save_and_load()
        unit = back.unit("r1")
        self.assertEqual(unit.side, "red")
        self.assertEqual(unit.cell, "a")
        self.assertAlmostEqual(unit.total_damage(None), 12.0)
        self.assertEqual(unit.ap, self.r1.ap)

    def test_03_round_trip_board(self) -> None:
        back = self.save_and_load()
        self.assertEqual(set(back.board.cells), set(self.board.cells))
        self.assertEqual(back.board.distance("a", "b"), self.board.distance("a", "b"))

    def test_04_round_trip_journal(self) -> None:
        before = len(self.state.journal.entries)
        back = self.save_and_load()
        self.assertEqual(len(back.journal.entries), before)

    def test_05_loaded_state_can_keep_playing(self) -> None:
        back = self.save_and_load()
        result = actions.use_skill(
            back, "b1", self.skills["execution_strike"], "a"
        )
        self.assertTrue(result, result.reason)
        self.assertGreater(back.unit("r1").total_damage(None), 0)

    def test_06_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError) as ctx:
            GameState.load(self.tmp / "nope.json")
        self.assertIn("存档不存在", str(ctx.exception))

    def test_07_corrupt_file_raises_not_silent(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{ 这不是 JSON", encoding="utf-8")
        with self.assertRaises(Exception):
            GameState.load(self.path)


if __name__ == "__main__":
    unittest.main()

class TestVersion(DeathCaseLike := unittest.TestCase):
    """存档版本：新引擎写 2，读到比自己新的要拒绝。"""

    def make_state(self):
        board = load_board(MAP_FILE)
        tpl = load_template(TPL_FILE)
        state = GameState(board=board)
        state.place(Unit.from_template(tpl, "u1", side="red", cell="a"), "a")
        return state

    def test_01_writes_current_version(self) -> None:
        import json
        state = self.make_state()
        tmpdir = ROOT / "save" / "_test_tmp"
        shutil.rmtree(tmpdir, ignore_errors=True)
        path = tmpdir / "v.json"
        state.save(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], SAVE_VERSION)
        shutil.rmtree(tmpdir, ignore_errors=True)

    def test_02_refuses_newer_version(self) -> None:
        import json
        state = self.make_state()
        tmpdir = ROOT / "save" / "_test_tmp"
        shutil.rmtree(tmpdir, ignore_errors=True)
        tmpdir.mkdir(parents=True, exist_ok=True)
        path = tmpdir / "future.json"
        data = state.to_dict()
        data["version"] = SAVE_VERSION + 1
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        with self.assertRaises(StateError):
            GameState.load(path)
        shutil.rmtree(tmpdir, ignore_errors=True)

    def test_03_accepts_old_version(self) -> None:
        import json
        state = self.make_state()
        tmpdir = ROOT / "save" / "_test_tmp"
        shutil.rmtree(tmpdir, ignore_errors=True)
        tmpdir.mkdir(parents=True, exist_ok=True)
        path = tmpdir / "old.json"
        data = state.to_dict()
        data["version"] = 1          # 老档：靠 from_dict 的兼容解析
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        back = GameState.load(path)
        self.assertIn("u1", back.units)
        shutil.rmtree(tmpdir, ignore_errors=True)
