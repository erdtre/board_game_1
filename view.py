"""图形界面 —— 在 24×24 米场地上自由走位。

用法
----
    python view.py               # 默认场景
    python view.py field

操作
----
    0            切到「移动」模式（点空地走过去）
    1..4         切到对应技能（点敌人施放）
    方向键        移动 1 米（Shift+方向 0.25 米）
    空格          结束当前单位行动
    Tab           查看下一个单位（只是看，不能替它行动）
    F5 / F9       快速存档 / 读档（save/quick.json）
    左键          点单位=查看 / 在技能模式下点敌人=攻击
    R / ESC       重开 / 退出

设计边界
--------
- 这个文件**不含规则**：伤害、斩杀率、射程全靠 engine/。
- 引擎不知道 pygame 的存在，换渲染器不用动引擎。
- **红方（red）由你操作，蓝/绿单位的回合由 AI 自动走**（规则在 engine/ai.py）。
  Tab 仍然可以查看它们，但轮不到你替它们行动。
"""

from __future__ import annotations

import math
import os
import random
import sys
from pathlib import Path

import pygame

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine import ai  # noqa: E402
from engine import auras  # noqa: E402
from engine.effects import EffectError  # noqa: E402
from engine.factions import outcome  # noqa: E402
from engine.geometry import unit_xy  # noqa: E402
from engine.preview import skill_preview  # noqa: E402
from engine.scenario import load_scenario  # noqa: E402
from engine.skill import load_skills  # noqa: E402
from engine.state import GameState  # noqa: E402
from engine.summon import SummonError  # noqa: E402
from engine.tags import load_tags  # noqa: E402
from engine.unit import load_templates  # noqa: E402
from engine.turn import (  # noqa: E402
    begin_round,
    begin_turn,
    current_unit,
    end_round,
    end_turn,
    is_round_over,
)

DATA = ROOT / "data"
SAVE_DIR = ROOT / "save"
# 图形界面只有一个快速存档位；要多个槽位用文本界面的 `save <名字>`
QUICK_SLOT = "quick"

SCALE = 28.0
MARGIN = 36
PANEL = 300
FPS = 60

RED = (206, 78, 78)
BLUE = (86, 132, 214)
GREEN = (92, 178, 116)
NEUTRAL = (170, 170, 170)
BG = (26, 28, 32)
GRID = (44, 48, 55)
GRID_MAJOR = (58, 64, 74)
TEXT = (222, 226, 232)
DIM = (140, 148, 160)
ACCENT = (240, 190, 90)
DANGER = (226, 120, 100)


def side_color(side: str):
    return {"red": RED, "blue": BLUE, "green": GREEN}.get(side, NEUTRAL)


class View:
    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.skills = load_skills(DATA / "skills")
        self.book = load_tags(DATA / "tags")
        self.templates = load_templates(DATA / "units")
        self.state = load_scenario(DATA / "scenarios" / f"{scenario}.json", DATA)
        begin_round(self.state, rng=random.Random(), book=self.book)
        begin_turn(self.state, self.book)

        active = self.active()
        self.selected: str | None = active.id if active is not None else None
        # "move" 或技能 id。**点敌人之前必须明确选一样东西**，不再自动挑技能
        self.mode: str = "move"
        self.hover_pos: tuple[int, int] | None = None
        self.hover_cost: tuple[float, float] | None = None   # (米, 行动力)
        self.trail: list[tuple[tuple[float, float], tuple[float, float]]] = []
        self.message = ""
        self.message_timer = 0

        pygame.init()
        pygame.display.set_caption("战棋 · 自由移动原型")
        width = int(24 * SCALE + MARGIN * 2 + PANEL)
        height = int(24 * SCALE + MARGIN * 2 + 96)
        self.screen = pygame.display.set_mode((width, height))
        self.dpi_scale = self._detect_dpi_scale()
        self.clock = pygame.time.Clock()
        self.font = self._font(15)
        self.font_big = self._font(19)
        self.font_small = self._font(12)

        # 开局第一个行动者可能就是 AI：先让它走完，别让玩家以为轮到自己了
        self.run_ai_turns()
        active = self.active()
        self.selected = active.id if active is not None else None
        self.result: str | None = outcome(self.state)   # "win" / "lose" / None

    # ---------- 工具 ----------

    @staticmethod
    def _font(size: int):
        path = pygame.font.match_font("microsoftyahei")
        if path:
            return pygame.font.Font(path, size)
        return pygame.font.SysFont(None, size + 2)

    def to_screen(self, xy) -> tuple[int, int]:
        return (int(MARGIN + xy[0] * SCALE), int(MARGIN + xy[1] * SCALE))

    def to_world(self, pos) -> tuple[float, float]:
        return ((pos[0] - MARGIN) / SCALE, (pos[1] - MARGIN) / SCALE)

    def unit_at_screen(self, pos, radius_px: float = 15):
        """点选单位：取**最近**的那个。

        以前返回字典里第一个命中的——两个单位挨着时，点中谁全看插入顺序，
        和"点到哪个圆"的直觉不符。
        """
        best = None
        best_gap = None
        for unit in self.state.units.values():
            if not unit.standing:
                continue
            if getattr(unit, "kind", "combatant") != "combatant":
                continue
            xy = unit_xy(self.state.board, unit)
            if xy is None:
                continue
            sx, sy = self.to_screen(xy)
            gap = math.hypot(pos[0] - sx, pos[1] - sy)
            if gap <= radius_px and (best_gap is None or gap < best_gap):
                best, best_gap = unit, gap
        return best

    # ---------- DPI ----------

    def _detect_dpi_scale(self) -> float:
        """窗口实际像素 / 逻辑画布。Windows 高 DPI 下这两个数不相等。

        鼠标事件给的是**窗口坐标**，而绘制用的是逻辑画布坐标，
        所以点击前要除掉这个倍数。等于 1.0 时什么都不做。
        """
        try:
            win_w, win_h = pygame.display.get_window_size()
        except Exception:      # pragma: no cover - 老版本 pygame
            return 1.0
        w, h = self.screen.get_size()
        if not w or not h:
            return 1.0
        scale = win_w / w
        if abs(win_h / h - scale) > 0.02:      # 两边不一致就别乱猜
            return 1.0
        return scale if scale > 1.001 else 1.0

    def logical_pos(self, pos):
        """窗口坐标 → 逻辑画布坐标（DPI 缩放下才有差别）。"""
        if self.dpi_scale == 1.0:
            return pos
        return (int(pos[0] / self.dpi_scale), int(pos[1] / self.dpi_scale))

    def active(self):
        return current_unit(self.state)

    def selected_unit(self):
        if self.selected is None:
            return None
        unit = self.state.units.get(self.selected)
        if unit is None or not unit.standing:
            return None
        return unit

    def current_skill(self):
        if self.mode == "move":
            return None
        return self.skills.get(self.mode)

    def is_active(self, unit) -> bool:
        active = self.active()
        return active is not None and unit.id == active.id

    def say(self, text: str) -> None:
        self.message = text
        self.message_timer = 180

    # ---------- 模式 ----------

    def choose_move(self) -> None:
        self.mode = "move"
        self.say("移动模式：点空地或按方向键")

    def choose_skill(self, index: int) -> None:
        unit = self.active()
        if unit is None:
            self.say("现在没有可行动的单位")
            return
        if index >= len(unit.skill_ids):
            self.say(f"{unit.name or unit.id} 只有 {len(unit.skill_ids)} 个技能")
            return
        sid = unit.skill_ids[index]
        skill = self.skills.get(sid)
        if skill is None:
            self.say(f"技能 {sid} 不存在")
            return
        self.mode = sid
        cost = actions.skill_cost(unit, skill, self.book)
        self.say(f"已选 {skill.name}（{cost}AP，射程 {skill.reach or 0:g} 米）")

    # ---------- 动作 ----------

    def try_move(self, world_pos) -> None:
        unit = self.active()
        if unit is None:
            self.say("现在没有可行动的单位")
            return
        if self.mode != "move":
            self.say("正在瞄准技能。按 0 切回移动")
            return
        here = unit_xy(self.state.board, unit)
        result = actions.move_to(self.state, unit.id, world_pos[0], world_pos[1])
        if not result:
            self.say(result.reason)
            return
        self.trail.append((here, unit_xy(self.state.board, unit)))

    def try_attack(self, target) -> None:
        unit = self.active()
        if unit is None or target is None:
            return
        skill = self.current_skill()
        if skill is None:
            self.say("先按 1–4 选一个技能，再点敌人")
            return
        preview = skill_preview(self.state, unit.id, skill, target.cell)
        if not preview.ok:
            self.say(preview.reason)
            return
        snapshot = self.state.to_dict()   # 视图没有 History，就地留一份快照做回滚
        try:
            result = actions.use_skill(
                self.state, unit.id, skill, target.cell,
                book=self.book, templates=self.templates,
            )
        except (EffectError, SummonError) as exc:
            self.state = GameState.from_dict(snapshot)
            self.say(f"打不出去：{exc}")
            return
        if not result:
            self.state = GameState.from_dict(snapshot)
            self.say(result.reason)
            return
        self.say(
            f"{skill.name}：{preview.distance_m:.1f} 米，"
            f"{preview.damage:.1f} 伤害，斩杀率 {preview.chance or 0:.1%}"
        )
        self.mode = "move"

    def nudge(self, dx: float, dy: float) -> None:
        unit = self.active()
        if unit is None:
            return
        here = unit_xy(self.state.board, unit)
        result = actions.move_to(self.state, unit.id, here[0] + dx, here[1] + dy)
        if not result:
            self.say(result.reason)
            return
        self.trail.append((here, unit_xy(self.state.board, unit)))

    def end_turn(self) -> None:
        end_turn(self.state, self.book)
        nxt = begin_turn(self.state, self.book)
        if nxt is None and is_round_over(self.state):
            end_round(self.state, self.book)   # 地块标签倒计时 + on_expire
            begin_round(self.state, rng=random.Random(), book=self.book)
            begin_turn(self.state, self.book)
        self.run_ai_turns()
        nxt = self.active()
        self.selected = nxt.id if nxt is not None else None
        self.mode = "move"
        self.trail.clear()
        if nxt is not None:
            self.say(f"轮到 {nxt.name or nxt.id}")

    def run_ai_turns(self) -> None:
        """把连续的非玩家回合自动走完，直到轮到 red。

        - **AI 单位**：规则在 `engine/ai.py`
        - **地块单位**：轮到它就把整片地的效果结算一遍（`auras.refresh_auras`），然后自动过

        文本界面 `play.py` 走的是同一套函数，两边不会有两套行为。
        """
        for _ in range(2 * len(self.state.turn_order) + 1):
            unit = self.active()
            if unit is None:
                return
            if auras.is_zone(unit):
                # 光环已在 begin_turn 里脉冲过；地块没有别的动作
                self.say(f"{unit.name or unit.id} 的光环结算")
                lines: list[str] = []
            elif ai.is_ai_controlled(unit):
                lines = ai.take_turn(
                    self.state, unit, self.skills, self.book,
                    templates=self.templates, rng=random.Random()
                )
            else:
                return
            for line in lines:
                print(line)
                self.say(line)
            end_turn(self.state, self.book)
            nxt = begin_turn(self.state, self.book)
            if nxt is None and is_round_over(self.state):
                end_round(self.state, self.book)   # 地块标签倒计时 + on_expire
                begin_round(self.state, rng=random.Random(), book=self.book)
                begin_turn(self.state, self.book)

    # ---------- 存档 / 读档 ----------

    def save_game(self) -> None:
        try:
            saved = self.state.save(SAVE_DIR / f"{QUICK_SLOT}.json")
        except OSError as exc:
            self.say(f"存档失败：{exc}")
            return
        self.say(f"已存档 {saved.name}（第 {self.state.round_no} 轮）")

    def load_game(self) -> None:
        path = SAVE_DIR / f"{QUICK_SLOT}.json"
        if not path.is_file():
            self.say("没有存档 —— 先按 F5 存一次")
            return
        try:
            state = GameState.load(path)
        except Exception as exc:  # noqa: BLE001  坏档不该把窗口带崩
            self.say(f"读档失败：{exc}")
            return
        self.state = state
        self.trail.clear()
        self.hover_pos = None
        self.mode = "move"
        begin_turn(self.state, self.book)   # 幂等
        self.run_ai_turns()                 # 存档可能正好停在 AI 的回合
        active = self.active()
        self.selected = active.id if active is not None else None
        self.result = outcome(self.state)
        self.say(f"已读档（第 {state.round_no} 轮）")

    def inspect_next(self) -> None:
        units = [
            u for u in self.state.units.values()
            if u.standing and getattr(u, "kind", "combatant") == "combatant"
        ]
        if not units:
            return
        ids = [u.id for u in units]
        if self.selected in ids:
            self.selected = units[(ids.index(self.selected) + 1) % len(units)].id
        else:
            self.selected = units[0].id
        unit = self.selected_unit()
        if unit is not None and not self.is_active(unit):
            self.say("只是查看 —— 现在不是它的回合")

    # ---------- 绘制 ----------

    def draw_board(self) -> None:
        area = pygame.Rect(MARGIN, MARGIN, int(24 * SCALE), int(24 * SCALE))
        pygame.draw.rect(self.screen, (32, 35, 40), area)
        for m in range(0, 25, 2):
            x = int(MARGIN + m * SCALE)
            y = int(MARGIN + m * SCALE)
            color = GRID_MAJOR if m % 8 == 0 else GRID
            pygame.draw.line(self.screen, color, (x, area.top), (x, area.bottom))
            pygame.draw.line(self.screen, color, (area.left, y), (area.right, y))
        pygame.draw.rect(self.screen, (70, 78, 90), area, 1)
        for m in range(0, 25, 4):
            label = self.font_small.render(f"{m}m", True, DIM)
            self.screen.blit(label, (int(MARGIN + m * SCALE) + 2, area.bottom + 2))
            self.screen.blit(label, (area.left - 26, int(MARGIN + m * SCALE) - 7))

    def draw_zones(self) -> None:
        overlay = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        for zone in self.state.units.values():
            if not zone.standing or getattr(zone, "kind", "combatant") != "zone":
                continue
            xy = unit_xy(self.state.board, zone)
            if xy is None:
                continue
            cx, cy = self.to_screen(xy)
            # 画出最大的那条光环（多个光环时只画范围最大的，避免叠一堆圆）
            radius_m = max((a.radius for a in getattr(zone, "auras", [])), default=0.0)
            radius = int(radius_m * SCALE)
            if radius <= 0:
                continue
            if "lava" in zone.id:
                rgb = (215, 110, 60)
            elif "mud" in zone.id:
                rgb = (120, 110, 90)
            else:
                rgb = (120, 140, 170)
            pygame.draw.circle(overlay, (rgb[0], rgb[1], rgb[2], 40), (cx, cy), radius)
            pygame.draw.circle(overlay, (rgb[0], rgb[1], rgb[2], 110), (cx, cy), radius, 2)
            label = self.font_small.render(zone.name or zone.id, True, rgb)
            overlay.blit(label, (cx - label.get_width() // 2, cy))
        self.screen.blit(overlay, (0, 0))

    def draw_range(self) -> None:
        unit = self.active()
        skill = self.current_skill()
        if unit is None or skill is None or skill.reach is None:
            return
        xy = unit_xy(self.state.board, unit)
        if xy is None:
            return
        cx, cy = self.to_screen(xy)
        radius = int(skill.reach * SCALE)
        # 满伤边界：flat 比例之内不掉伤害，超过才开始衰减。
        # 只画最大射程圈的话，玩家看不出"从哪里开始掉伤害"。
        full_damage_m = skill.flat * skill.reach
        overlay = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        for i in range(6, 0, -1):
            pygame.draw.circle(overlay, (90, 150, 220, 10), (cx, cy), int(radius * i / 6))
        pygame.draw.circle(overlay, (120, 180, 240, 110), (cx, cy), radius, 2)
        if full_damage_m > 0.01:
            inner = int(full_damage_m * SCALE)
            pygame.draw.circle(overlay, (150, 220, 170, 120), (cx, cy), inner, 1)
        self.screen.blit(overlay, (0, 0))
        label = self.font_small.render(
            f"{skill.name} 射程 {skill.reach:g}m", True, (150, 200, 245)
        )
        self.screen.blit(label, (cx + 8, cy - radius - 16))
        if full_damage_m > 0.01:
            tag = self.font_small.render(f"满伤 ≤{full_damage_m:.1f}m", True, (150, 220, 170))
            self.screen.blit(tag, (cx + 8, cy - radius - 2))

    def draw_trail(self) -> None:
        for start, end in self.trail:
            if start is None or end is None:
                continue
            pygame.draw.line(
                self.screen, (120, 190, 130), self.to_screen(start), self.to_screen(end), 2
            )

    def draw_units(self) -> None:
        for unit in self.state.units.values():
            if not unit.standing:
                continue
            if getattr(unit, "kind", "combatant") != "combatant":
                continue
            xy = unit_xy(self.state.board, unit)
            if xy is None:
                continue
            sx, sy = self.to_screen(xy)
            color = side_color(unit.side)
            acting = self.is_active(unit)
            if not acting:
                # 不是它的回合 → 整体压暗，一眼能看出谁在行动
                color = tuple(int(c * 0.5) for c in color)
            pygame.draw.circle(self.screen, (12, 14, 18), (sx, sy), 13)
            pygame.draw.circle(self.screen, color, (sx, sy), 11)
            if acting:
                pygame.draw.circle(self.screen, ACCENT, (sx, sy), 17, 2)
                pygame.draw.circle(self.screen, ACCENT, (sx, sy), 22, 1)
                pygame.draw.polygon(
                    self.screen, ACCENT,
                    [(sx, sy - 30), (sx - 7, sy - 40), (sx + 7, sy - 40)],
                )
            elif self.selected == unit.id:
                # Tab 查看中：画一圈细灰环，和"金圈=当前行动者"区分开，
                # 免得玩家以为选中了就能替它行动
                pygame.draw.circle(self.screen, DIM, (sx, sy), 17, 1)
            name = self.font_small.render(
                unit.name or unit.id, True, TEXT if acting else DIM
            )
            self.screen.blit(name, (sx - name.get_width() // 2, sy + 14))

    @staticmethod
    def terrain_color(unit) -> tuple[int, int, int]:
        """地块单位在顺序条上的颜色（靠模板 id 认，不靠名字）。"""
        tid = getattr(unit, "template_id", "") or ""
        if "fire" in tid or "lava" in tid:
            return (215, 110, 60)
        if "water" in tid:
            return (90, 140, 200)
        if "snow" in tid:
            return (200, 210, 225)
        if "flammable" in tid:
            return (200, 170, 70)
        if "fragile" in tid:
            return (150, 150, 160)
        return (140, 125, 100)      # 难行地面一类

    def draw_turn_strip(self) -> None:
        """顶部出手顺序条：谁先谁后一目了然。

        地块单位只画一根**窄色块**、不写名字（2026-12-08 用户要求）：
        一片地图上可能有十几个地块，写全名会把整条挤爆。
        """
        x = MARGIN
        active = self.active()
        head = self.font_small.render("出手顺序", True, DIM)
        self.screen.blit(head, (x, 6))
        x += head.get_width() + 10
        for uid in self.state.turn_order:
            unit = self.state.units.get(uid)
            if unit is None or not unit.standing:
                continue
            now = active is not None and uid == active.id
            if getattr(unit, "kind", "combatant") == "zone":
                block = pygame.Rect(x, 6, 7, 16)
                pygame.draw.rect(self.screen, self.terrain_color(unit), block, border_radius=2)
                if now:
                    pygame.draw.rect(self.screen, ACCENT, block.inflate(4, 4), 1, border_radius=3)
                x += block.width + 4
                continue
            label = unit.name or unit.id
            txt = self.font_small.render(label, True, (20, 20, 24) if now else (205, 210, 220))
            chip = pygame.Rect(x, 4, txt.get_width() + 14, 20)
            pygame.draw.rect(self.screen, ACCENT if now else (52, 56, 64), chip, border_radius=4)
            self.screen.blit(txt, (x + 7, 6))
            x += chip.width + 6

    def draw_panel(self) -> None:
        left = int(MARGIN * 2 + 24 * SCALE)
        pygame.draw.rect(self.screen, (22, 24, 28), (left, 0, PANEL, self.screen.get_height()))
        x = left + 14
        y = 16

        active = self.active()
        self.screen.blit(self.font_big.render(f"第 {self.state.round_no} 轮", True, TEXT), (x, y))
        y += 28
        if active is not None:
            self.screen.blit(
                self.font.render(f"● 行动中：{active.name or active.id}", True, ACCENT), (x, y)
            )
            y += 22
            self.screen.blit(
                self.font.render(f"行动力 {active.ap:g} / {active.ap_max.value:g}", True, TEXT),
                (x, y),
            )
            y += 22
            self.screen.blit(
                self.font_small.render(
                    f"抗性 {active.resist.value:g}   伤害积累 {active.total_damage(None):g}",
                    True, DIM,
                ),
                (x, y),
            )
            y += 26
        else:
            self.screen.blit(self.font.render("本轮结束", True, DIM), (x, y))
            y += 26

        # ---- 模式选择：0 移动 / 1..n 技能 ----
        unit = self.selected_unit()
        if unit is None:
            self.screen.blit(self.font.render("按空格推进回合", True, DIM), (x, y))
            self._draw_message(x)
            return

        acting = self.is_active(unit)
        tag = "（当前行动者）" if acting else "（查看中，不能行动）"
        self.screen.blit(
            self.font.render(f"{unit.name or unit.id} {tag}", True, TEXT if acting else DIM),
            (x, y),
        )
        y += 24

        entries = [("0", "移动", "move")]
        for i, sid in enumerate(unit.skill_ids):
            skill = self.skills.get(sid)
            if skill is None:
                continue
            reach = f"{skill.reach:g}m" if skill.reach else "相邻"
            cost = actions.skill_cost(unit, skill, self.book)
            entries.append((str(i + 1), f"{skill.name}  {cost}AP  {reach}", sid))

        for hot, label, value in entries:
            chosen = self.mode == value
            color = ACCENT if chosen else TEXT
            prefix = "●" if chosen else " "
            self.screen.blit(
                self.font.render(f"{prefix} {hot}. {label}", True, color), (x, y)
            )
            y += 21

        y += 6
        if not acting:
            self.screen.blit(
                self.font_small.render("只有高亮的那个单位能行动", True, DANGER), (x, y)
            )
            y += 18

        # ---- 悬停预估 ----
        hovered = self.hovered_unit()
        skill = self.current_skill()
        if hovered is not None and skill is not None and acting and hovered.id != unit.id:
            preview = skill_preview(self.state, unit.id, skill, hovered.cell)
            y += 6
            self.screen.blit(self.font_small.render("目标预估", True, DIM), (x, y))
            y += 18
            if preview.ok:
                lines = [
                    f"距离 {preview.distance_m:.1f} 米",
                    f"伤害 {preview.damage:.1f}（威力 {preview.power:.0%}）",
                    f"斩杀率 {preview.chance or 0:.1%}",
                ]
            else:
                lines = [preview.reason]
            for line in lines:
                self.screen.blit(self.font.render(line, True, TEXT), (x, y))
                y += 19

        self._draw_message(x)

    def _draw_message(self, x: int) -> None:
        if self.message_timer <= 0:
            return
        self.message_timer -= 1
        y = self.screen.get_height() - 46
        self.screen.blit(self.font.render(self.message, True, ACCENT), (x, y))

    def hovered_unit(self):
        if self.hover_pos is None:
            return None
        return self.unit_at_screen(self.hover_pos)

    # ---------- 主循环 ----------

    def frame(self) -> None:
        self.result = outcome(self.state)
        self.hover_cost = self._hover_move_cost()
        self.screen.fill(BG)
        self.draw_board()
        self.draw_zones()
        self.draw_trail()
        self.draw_range()
        self.draw_units()
        self.draw_turn_strip()
        self.draw_panel()
        self.draw_hover_hint()
        self.draw_result()

    def _hover_move_cost(self) -> tuple[float, float] | None:
        """悬停位置 → （米, 行动力）。只在本方回合、移动模式下算。"""
        if self.hover_pos is None or self.mode != "move":
            return None
        unit = self.active()
        if unit is None or not self.is_active(unit):
            return None
        here = unit_xy(self.state.board, unit)
        if here is None:
            return None
        world = self.to_world(self.hover_pos)
        gap = math.dist(here, world)
        if gap < 1e-6:
            return None
        return (gap, gap * actions.move_cost(unit, self.book))

    def draw_hover_hint(self) -> None:
        """鼠标悬停时预告"这一步要花多少行动力"。

        以前只有走完之后的报错（"行动力不足"），点下去才知道代价。
        超出现有行动力时数字变红，提示别点。
        """
        info = self.hover_cost
        if info is None or self.hover_pos is None:
            return
        gap, cost = info
        unit = self.active()
        enough = unit is not None and cost <= unit.ap
        color = ACCENT if enough else DANGER
        text = f"{gap:.2f} 米 → {cost:.1f} AP"
        surf = self.font_small.render(text, True, color)
        x = self.hover_pos[0] + 14
        y = self.hover_pos[1] - 24
        box = surf.get_rect(topleft=(x, y)).inflate(10, 6)
        plate = pygame.Surface(box.size, pygame.SRCALPHA)
        plate.fill((0, 0, 0, 175))
        self.screen.blit(plate, box.topleft)
        self.screen.blit(surf, (x, y))

    def draw_result(self) -> None:
        """胜负横幅。分出来之后不再接受操作，只认 ESC / 关窗口。"""
        if self.result is None:
            return
        if self.result == "win":
            text, color = "胜利 —— 红方清场", ACCENT
        elif self.result == "lose":
            text, color = "失败 —— 红方全灭", DANGER
        else:  # 目前只有两种，加了新的先说清楚
            text, color = f"对局结束：{self.result}", TEXT
        surf = self.font_big.render(text, True, color)
        cx = int(MARGIN + 12 * SCALE)
        cy = int(MARGIN + 12 * SCALE)
        box = surf.get_rect(center=(cx, cy)).inflate(36, 24)
        plate = pygame.Surface(box.size, pygame.SRCALPHA)
        plate.fill((0, 0, 0, 190))
        self.screen.blit(plate, box.topleft)
        pygame.draw.rect(self.screen, color, box, 2, border_radius=6)
        self.screen.blit(surf, surf.get_rect(center=(cx, cy)))

    def run(self, autotest: bool = False) -> None:
        running = True
        frames = 0
        while running:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    running = False
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_F5:
                    self.save_game()       # 存档/读档在胜负判定之前处理：输了也能读回
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_F9:
                    self.load_game()
                elif self.result is not None:
                    # 已经分出胜负：不再接受走位/出手，避免"打完了还能继续"
                    continue
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_SPACE:
                        self.end_turn()
                    elif event.key == pygame.K_0:
                        self.choose_move()
                    elif event.key in (pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4):
                        self.choose_skill(event.key - pygame.K_1)
                    elif event.key == pygame.K_TAB:
                        self.inspect_next()
                    elif event.key in (
                        pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN
                    ):
                        step = 0.25 if pygame.key.get_mods() & pygame.KMOD_SHIFT else 1.0
                        d = {
                            pygame.K_LEFT: (-step, 0.0),
                            pygame.K_RIGHT: (step, 0.0),
                            pygame.K_UP: (0.0, -step),
                            pygame.K_DOWN: (0.0, step),
                        }[event.key]
                        self.nudge(*d)
                elif event.type == pygame.MOUSEMOTION:
                    self.hover_pos = self.logical_pos(event.pos)
                elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    pos = self.logical_pos(event.pos)
                    hit = self.unit_at_screen(pos)
                    if hit is not None and self.is_active(hit):
                        self.selected = hit.id
                    elif hit is not None and self.current_skill() is not None:
                        self.try_attack(hit)
                    elif hit is not None:
                        self.selected = hit.id
                        self.say("只是查看 —— 现在不是它的回合")
                    else:
                        self.try_move(self.to_world(pos))

            self.frame()
            pygame.display.flip()
            self.clock.tick(FPS)
            frames += 1

            if autotest and frames >= 3:
                self.autotest_report()
                running = False

        pygame.quit()

    def autotest_report(self) -> None:
        print("=== 自检 ===")
        print("场景:", self.scenario, "单位数:", len(self.state.units))
        for unit in self.state.units.values():
            print(
                f"  {unit.id:10s} kind={unit.kind:9s} cell={unit.cell or '-':4s} "
                f"pos={tuple(round(v, 1) for v in (unit.pos or (0, 0)))} ap={unit.ap:g}"
            )
        active = self.active()
        print("当前行动:", active.id if active else "-", "| 模式:", self.mode)
        self.choose_skill(0)
        print("选技能后 mode:", self.mode)
        self.choose_move()
        print("切回移动 mode:", self.mode)


def main() -> None:
    scenario = sys.argv[1] if len(sys.argv) > 1 else "field"
    autotest = os.environ.get("VIEW_AUTOTEST") == "1"
    if autotest:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    view = View(scenario)
    view.run(autotest=autotest)


if __name__ == "__main__":
    main()
