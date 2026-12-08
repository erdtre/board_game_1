"""文本界面 —— 在终端里玩这个战棋。

用法
----
    python play.py                # 默认场景 data/scenarios/demo.json
    python play.py demo1          # 指定别的场景

设计原则
--------
1. **不含任何规则**。所有判定都调 `engine/`，界面只负责打印和收键盘输入。
   想改规则请改引擎或 data/，不要改这里。
2. **概率必须可见**。这是本设计"没有血条、只有斩杀概率"的前提：
   每个单位都显示 伤害积累 / 抗性 / 斩杀率，玩家才能做决策。
3. **一次只做一个动作**。每个动作前存快照，失败就回滚，保证不会出现
   "扣了行动力但技能没打出去"的状态。
"""

from __future__ import annotations

import random
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine import ai  # noqa: E402
from engine import auras  # noqa: E402
from engine.effects import EffectError  # noqa: E402
from engine.summon import SummonError  # noqa: E402
from engine.checks import death_probability  # noqa: E402
from engine.factions import outcome  # noqa: E402
from engine.geometry import distance, meters  # noqa: E402
from engine.history import History  # noqa: E402
from engine.scenario import load_scenario  # noqa: E402
from engine.skill import load_skills, valid_targets  # noqa: E402
from engine.tags import load_tags  # noqa: E402
from engine.turn import (  # noqa: E402
    begin_round,
    begin_turn,
    current_unit,
    end_round,
    end_turn,
    is_round_over,
)
from engine.unit import load_templates  # noqa: E402
from engine.state import GameState  # noqa: E402

DATA = ROOT / "data"
# 存档目录。文件名由玩家给，会先过滤掉目录分隔符（见 Game.save_path）
SAVE_DIR = ROOT / "save"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

SIDE_LABEL = {"red": "红", "blue": "蓝", "green": "绿", "neutral": "中"}

# 胜负文案：engine 只说 "win"/"lose"，怎么讲给人听是界面的事
RESULT_TEXT = {
    "win": "你赢了 —— 红方清场",
    "lose": "你输了 —— 红方全灭",
}

HELP = """
命令
  h            帮助
  b            重画棋盘
  u            单位详情
  m <格>        当前单位移动到相邻格          例：m c07
  s <技能> <格>  当前单位对某格施放技能        例：s fire_slash c03
  t <技能>      只列出该技能当前能打的格（不施放）
  d <技能>      打印距离→伤害→斩杀率表（距离衰减）
  e            结束当前单位行动
  r            本轮走完后，开始下一轮
  z            撤销上一步
  save [名字]   存档到 save/名字.json          例：save 第二回合（默认 quick）
  load [名字]   读档（会替换当前棋盘）          例：load 第二回合
  q            退出

红方（red）由你操作；蓝、绿、中立单位不归你管——
蓝/绿单位的回合由 AI 自动走，走完才轮到你输入。
"""


def _width(text: str) -> int:
    """显示宽度：中日韩全角字符算 2 格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


class Game:
    def __init__(self, scenario: str) -> None:
        self.skills = load_skills(DATA / "skills")
        self.book = load_tags(DATA / "tags")
        self.templates = load_templates(DATA / "units")
        self.history = History(limit=20)
        self.scenario = scenario
        self.reset()

    # ---------- 开局 ----------

    def reset(self) -> None:
        path = DATA / "scenarios" / f"{self.scenario}.json"
        if not path.is_file():
            raise SystemExit(
                f"找不到场景 {path}\n"
                f"可用场景：{'、'.join(p.stem for p in sorted((DATA / 'scenarios').glob('*.json')))}"
            )
        self.state = load_scenario(path, DATA)
        self._log_seen = len(self.state.journal.entries)
        begin_round(self.state, rng=random.Random(), book=self.book)
        begin_turn(self.state, self.book)

    # ---------- 取值辅助 ----------

    def p_of(self, unit) -> float:
        """该单位当前的斩杀概率（全部伤害类型之和）。"""
        return death_probability(unit.total_damage(None), unit.resist.value)

    def damage_text(self, unit) -> str:
        parts = [f"{t}{s.value:g}" for t, s in unit.damage.items() if s.value]
        return " ".join(parts) if parts else "无"

    def tags_text(self, tags) -> str:
        if not tags:
            return "-"
        out = []
        for ref in tags:
            tag_def = self.book.get(ref.id)
            label = (tag_def.label if tag_def else "") or ref.id
            piece = label
            if ref.stacks > 1:
                piece += f"×{ref.stacks}"
            if ref.duration is not None:
                piece += f"({ref.duration})"
            out.append(piece)
        return "、".join(out)

    def tiles_text(self, cell_id: str) -> str:
        """这一格上站着哪些地块单位（2026-12-08：取代原来的"地块标签"列）。"""
        names = [
            (u.name or u.template_id)
            for u in self.state.units.values()
            if u.standing and u.kind == "zone" and u.cell == cell_id
        ]
        return "、".join(names) if names else "-"

    def movable_cells(self, unit) -> list[str]:
        cost = actions.move_cost(unit, self.book)
        if unit.ap < cost:
            return []
        return [
            cid
            for cid in self.state.board.neighbor_ids(unit.cell)
            if self.state.unit_at(cid) is None
        ]

    # ---------- 显示 ----------

    def show_board(self) -> None:
        state = self.state
        active = current_unit(state)
        focus = active.cell if active is not None else None
        shown = list(state.board)
        note = ""
        if focus is not None:
            hops = state.board.distances_from(focus)
            shown = [c for c in state.board if hops.get(c.id, 10**6) <= 3]
            if len(shown) < len(state.board):
                note = f"   视野：{focus} 周围 3 步（{len(shown)}/{len(state.board)} 格）"

        rows = [("格", "地形", "单位", "相邻格", "地块")]
        for cell in shown:
            unit = state.unit_at(cell.id)
            who = f"{(unit.name or unit.id)}[{unit.ap:g}AP]" if unit else "-"
            rows.append(
                (
                    cell.id,
                    cell.terrain_type or "-",
                    who,
                    " ".join(cell.neighbors),
                    self.tiles_text(cell.id),
                )
            )
        widths = [max(_width(r[i]) for r in rows) for i in range(len(rows[0]))]
        print()
        print(f"=== 第 {state.round_no} 轮 ==={note}")
        for row in rows:
            line = "  ".join(pad(col, widths[i]) for i, col in enumerate(row))
            print("  " + line.rstrip())

    def show_units(self) -> None:
        state = self.state
        print()
        for unit in state.units.values():
            if not unit.standing:
                continue
            mark = ">" if unit.id == state.active_unit_id else " "
            side = SIDE_LABEL.get(unit.side, unit.side)
            print(
                f" {mark} {unit.id:<5}【{side}】{pad(unit.name or unit.id, 12)}"
                f"AP {unit.ap:g}/{unit.ap_max.value:g}   "
                f"抗性 {unit.resist.value:g}   伤害 {self.damage_text(unit)}   "
                f"斩杀率 {self.p_of(unit):.1%}"
            )
            tags = self.tags_text(list(unit.tags.values()))
            if tags != "-":
                print(f"      标签：{tags}")

    def show_active(self) -> None:
        unit = current_unit(self.state)
        if unit is None:
            print("\n当前没有可行动的单位。输入 r 开始下一轮。")
            return
        cost = actions.move_cost(unit, self.book)
        movable = self.movable_cells(unit)
        print(
            f"\n>> 轮到 {unit.name or unit.id}（{unit.id}），剩余 {unit.ap:g} 行动力"
            f"；移动一格 {cost}AP"
        )
        print(f"  可移动：{' '.join(movable) or '无'}")
        for sid in unit.skill_ids:
            skill = self.skills.get(sid)
            if skill is None:
                continue
            sc = actions.skill_cost(unit, skill, self.book)
            targets = valid_targets(self.state, unit.id, skill, book=self.book)
            state_text = "可用" if unit.ap >= sc else "行动力不足"
            print(
                f"  [{sid}] {pad(skill.name or sid, 10)} {sc}AP  {state_text}"
                f"  目标：{' '.join(targets) or '无'}"
            )

    def show_detail(self) -> None:
        state = self.state
        print()
        print("=== 单位详情 ===")
        for unit in state.units.values():
            if not unit.standing:
                print(f"  {unit.id}  {unit.name or ''}（已失去战斗能力，移出棋盘）")
                continue
            template = self.templates.get(unit.template_id)
            tname = (getattr(template, "name", "") or "") or unit.template_id
            print(f"  {unit.id}  {unit.name or ''}   模板 {tname}   所在格 {unit.cell}")
            print(
                f"      AP {unit.ap:g}/{unit.ap_max.value:g}   抗性 {unit.resist.value:g}"
                f"   先攻 {unit.initiative.value:g}   伤害 {self.damage_text(unit)}"
                f"   斩杀率 {self.p_of(unit):.1%}"
            )
            skills = [self.skills[s].name or s for s in unit.skill_ids if s in self.skills]
            print(f"      技能：{'、'.join(skills) or '无'}")
            tags = self.tags_text(list(unit.tags.values()))
            if tags != "-":
                print(f"      标签：{tags}")
    def do_dist(self, skill_id: str) -> None:
        unit = self._active()
        if unit is None:
            return
        skill = self.skills.get(skill_id)
        if skill is None:
            print(f"没有技能 {skill_id!r}")
            return

        base = sum(
            float(e.get("amount", 0))
            for e in skill.effects
            if e.get("op") == "damage_add" and float(e.get("amount", 0)) > 0
        )
        name = skill.name or skill_id

        if skill.reach is None:
            print(f"\n{name}：无距离衰减（基伤 {base:g}）")
        else:
            print(
                f"\n{name}：基伤 {base:g}   射程 {skill.reach:g} 米   "
                f"前 {skill.flat:.0%} 不衰减"
            )
            print("  距离     威力     伤害")
            step = 1.0
            while step <= skill.reach + 1e-9:
                sc = skill.power_scale(step)
                print(f"  {step:5.1f}m  {sc:6.0%}  {base * sc:6.1f}")
                step += 1.0

        if unit.cell is None:
            return
        here = self.state.board.cell(unit.cell).center
        targets = set(valid_targets(self.state, unit.id, skill, book=self.book))
        print(f"\n  {'目标':<5}{'距离':>7}{'威力':>7}{'伤害':>7}{'斩杀率':>9}   可打")
        for other in self.state.units.values():
            if other.id == unit.id or not other.standing or other.cell is None:
                continue
            d_m = meters(distance(here, self.state.board.cell(other.cell).center))
            sc = skill.power_scale(d_m)
            dmg = base * sc
            chance = death_probability(
                other.total_damage(None) + dmg, other.resist.value
            )
            ok = "是" if other.cell in targets else "否"
            print(
                f"  {other.id:<5}{d_m:7.1f}{sc:7.0%}{dmg:7.1f}"
                f"{chance:9.1%}   {ok}"
            )

    def flush_log(self) -> None:
        entries = self.state.journal.entries
        for entry in entries[self._log_seen:]:
            print(f"   · {entry}")
        self._log_seen = len(entries)

    # ---------- 动作 ----------

    def _active(self):
        unit = current_unit(self.state)
        if unit is None:
            print("现在没有可行动的单位，输入 r 开始下一轮。")
        return unit

    def do_move(self, cell: str) -> None:
        unit = self._active()
        if unit is None:
            return
        self.history.record(self.state)
        result = actions.move(self.state, unit.id, cell, book=self.book)
        if not result:
            self.history.drop_last()
            print(f"走不了：{result.reason}")
            return
        self.flush_log()

    def do_skill(self, skill_id: str, cell: str) -> None:
        unit = self._active()
        if unit is None:
            return
        skill = self.skills.get(skill_id)
        if skill is None:
            print(f"没有技能 {skill_id!r}。可用：{'、'.join(self.skills)}")
            return
        if skill_id not in unit.skill_ids:
            print(f"{unit.name or unit.id} 没学 {skill_id}")
            return
        self.history.record(self.state)
        try:
            result = actions.use_skill(
                self.state,
                unit.id,
                skill,
                cell,
                rng=random.Random(),
                book=self.book,
                templates=self.templates,
            )
        except (EffectError, SummonError) as exc:
            # 效果链执行到一半炸了（模板不存在、召唤点被占…）：行动力已经扣过，
            # 必须真的回到快照，否则就是"花了 3AP 什么都没发生"
            self._rollback()
            print(f"打不出去：{exc}")
            return
        if not result:
            self.history.drop_last()   # 规则拒绝，状态没变：丢掉这个多余的撤销点
            print(f"打不出去：{result.reason}")
            return
        self.flush_log()

    def do_targets(self, skill_id: str) -> None:
        unit = self._active()
        if unit is None:
            return
        skill = self.skills.get(skill_id)
        if skill is None:
            print(f"没有技能 {skill_id!r}")
            return
        targets = valid_targets(self.state, unit.id, skill, book=self.book)
        print(f"{skill.name or skill_id} 能打的格：{' '.join(targets) or '无'}")

    def do_end(self) -> None:
        self.history.record(self.state)
        nxt = end_turn(self.state, self.book)
        if nxt is not None:
            begin_turn(self.state, self.book)
        self.flush_log()
        if current_unit(self.state) is None and is_round_over(self.state):
            print("本轮结束。输入 r 开始下一轮。")

    def do_round(self) -> None:
        if not is_round_over(self.state):
            print("本轮还没走完，不能开新一轮。")
            return
        self.history.record(self.state)
        # 先收尾上一轮：地块标签倒计时 -1 并跑 on_expire。漏了这步，
        # 地块上的火/泥在真实对局里永远不会到期（只有测试里跑过 end_round）。
        end_round(self.state, self.book)
        begin_round(self.state, rng=random.Random(), book=self.book)
        begin_turn(self.state, self.book)
        self.flush_log()

    # ---------- 人机单位 ----------

    def run_ai(self) -> None:
        """把连续的非玩家回合跑完，直到轮到 red 或本轮结束。

        两种"不需要玩家输入"的回合都在这里自动过：
        - **AI 单位**：走位/出手（`engine/ai.py`）
        - **地块单位**：结算整片地的效果就结束（`engine/auras.refresh_auras`），它没有选择可做

        为什么放在界面层：引擎只负责"动一个单位一个回合"，推进回合仍然是
        `end_turn` / `begin_turn`——日志、撤销、轮次结算一条都不变。
        这些动作**不进 history**：撤销是给玩家用的，应该退回玩家上一个动作。
        """
        for _ in range(2 * len(self.state.turn_order) + 1):
            unit = current_unit(self.state)
            if unit is None:
                return
            if auras.is_zone(unit):
                # 光环已经在 begin_turn 里脉冲过了（它没有别的动作可做）
                label = f"地块 {unit.name or unit.id}"
                if unit.patch:
                    label += f"（整片 {unit.patch}）"
                print(f"\n-- {label} 的光环 --")
            elif ai.is_ai_controlled(unit):
                print(f"\n-- AI：{unit.name or unit.id}（{unit.side}）行动 --")
                for line in ai.take_turn(
                    self.state, unit, self.skills, self.book,
                    templates=self.templates, rng=random.Random(),
                ):
                    print(f"   {line}")
            else:
                return
            self.flush_log()
            nxt = end_turn(self.state, self.book)
            if nxt is not None:
                begin_turn(self.state, self.book)
            if current_unit(self.state) is None and is_round_over(self.state):
                print("本轮结束。输入 r 开始下一轮。")
                return

    def _rollback(self) -> None:
        """退回上一次 `history.record()` 的快照。

        注意 `History.undo()` 是"返回旧状态"，不会原地改——所以必须赋回 `self.state`。
        """
        previous = self.history.undo(self.state)
        if previous is not None:
            self.state = previous
            self._log_seen = len(self.state.journal.entries)

    def do_undo(self) -> None:
        previous = self.history.undo(self.state)
        if previous is None:
            print("没有可撤销的操作。")
            return
        self.state = previous
        self._log_seen = len(self.state.journal.entries)
        print("已撤销一步。")

    # ---------- 存档 / 读档 ----------

    @staticmethod
    def save_path(name: str) -> Path:
        """把玩家给的名字变成 `save/` 下的文件名。

        只留字母数字和 `-_`：既挡住 `../` 写到仓库外面，也顺手滤掉 Windows 的
        非法字符（`:` `*` `?` 等）。全被滤光时退回 `quick` —— 存档失败没意义，
        能存下来比报错重要。
        """
        safe = "".join(ch for ch in name if ch.isalnum() or ch in "-_")
        return SAVE_DIR / f"{safe or 'quick'}.json"

    def do_save(self, name: str = "quick") -> None:
        path = self.save_path(name)
        try:
            saved = self.state.save(path)
        except OSError as exc:
            print(f"存档失败：{exc}")
            return
        print(f"已存档：{saved}（第 {self.state.round_no} 轮）")

    def do_load(self, name: str = "quick") -> None:
        path = self.save_path(name)
        if not path.is_file():
            have = "、".join(p.stem for p in sorted(SAVE_DIR.glob("*.json"))) or "无"
            print(f"没有存档 {path.name}。现有：{have}")
            return
        try:
            state = GameState.load(path)
        except Exception as exc:  # noqa: BLE001  坏档不该把程序带崩
            print(f"读档失败（{path.name}）：{exc}")
            return
        self.state = state
        # 跨存档的撤销没有意义：历史里是"上一局"的快照，留着会退到别的局面
        self.history = History(limit=20)
        self._log_seen = len(state.journal.entries)
        begin_turn(self.state, self.book)   # 幂等：存档若停在"回合未开始"会补跑钩子
        current = current_unit(self.state)
        who = (current.name or current.id) if current is not None else "无人"
        print(f"已读档：{path.name}（第 {state.round_no} 轮，当前 {who}）")
        for entry in state.journal.entries[-5:]:
            print(f"   · {entry}")


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    scenario = args[0] if args else "demo"
    try:
        game = Game(scenario)
    except SystemExit as exc:
        print(exc)
        return

    print(f"场景 {scenario}｜技能 {len(game.skills)} 个｜标签 {len(game.book.defs)} 个")
    print("输入 h 看命令，q 退出。")
    game.flush_log()

    while True:
        game.run_ai()          # 非玩家阵营先自己走完，再交给玩家
        # 胜负要在"AI 走完"之后立刻判：红方可能就在这一段被打光，
        # 不然会多播一轮 AI 互殴才提示结束
        result = outcome(game.state)
        game.show_board()
        game.show_units()
        if result:
            print(f"\n对局结束：{RESULT_TEXT[result]}")
            break
        game.show_active()

        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue

        head, *rest = line.split()
        cmd = head.lower()

        if cmd in ("q", "quit", "exit"):
            break
        elif cmd in ("h", "help", "?"):
            print(HELP)
            continue
        elif cmd in ("b", "board"):
            continue
        elif cmd in ("u", "units"):
            game.show_detail()
            continue
        elif cmd in ("m", "move"):
            if len(rest) != 1:
                print("用法：m <格>")
                continue
            game.do_move(rest[0])
        elif cmd in ("s", "skill"):
            if len(rest) != 2:
                print("用法：s <技能> <格>")
                continue
            game.do_skill(rest[0], rest[1])
        elif cmd in ("d", "dist"):
            if len(rest) != 1:
                print("用法：d <技能>")
                continue
            game.do_dist(rest[0])
        elif cmd == "t":
            if len(rest) != 1:
                print("用法：t <技能>")
                continue
            game.do_targets(rest[0])
        elif cmd in ("e", "end"):
            game.do_end()
        elif cmd in ("r", "round"):
            game.do_round()
        elif cmd in ("z", "undo"):
            game.do_undo()
        elif cmd in ("save", "w"):
            game.do_save(rest[0] if rest else "quick")
        elif cmd in ("load", "l"):
            game.do_load(rest[0] if rest else "quick")
        else:
            print(f"不认识的命令 {cmd!r}，输入 h 看帮助。")


if __name__ == "__main__":
    main()
