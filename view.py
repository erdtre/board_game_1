"""图形界面 —— 在 24×24 米场地上自由走位。

用法
----
    python view.py               # 默认场景 data/scenarios/field.json
    python view.py field

操作
----
    左键点单位      选中
    左键点空地      走过去（1 米 = 1 点行动力，走不动会提示）
    1..9            切换选中的技能（决定射程圈）
    左键点敌方      用当前技能攻击
    空格            结束当前单位行动
    R               重开
    ESC             退出

设计边界
--------
- 这个文件**不含规则**：伤害、判定、行动力全由 `engine/` 算。
- 引擎不知道 pygame 的存在；换渲染器不用动引擎。
- 障碍、寻路、碰撞切片：现在只有"目标点不能离别的单位太近"这一条。
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import pygame

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import actions  # noqa: E402
from engine.checks import death_probability  # noqa: E402
from engine.factions import outcome  # noqa: E402
from engine.geometry import unit_xy  # noqa: E402
from engine.scenario import load_scenario  # noqa: E402
from engine.skill import distance_m, load_skills  # noqa: E402
from engine.tags import load_tags  # noqa: E402
from engine.turn import (  # noqa: E402
    begin_round,
    begin_turn,
    current_unit,
    end_turn,
    is_round_over,
)

DATA = ROOT / "data"

SCALE = 28.0            # 每米多少像素
MARGIN = 36
PANEL = 280
FPS = 60

RED = (206, 78, 78)
BLUE = (86, 132, 214)
GREEN = (92, 178, 116)
NEUTRAL = (170, 170, 170)
BG = (26, 28, 32)
GRID = (44, 48, 55)
GRID_MAJOR = (58, 64, 74)
TEXT = (222, 226, 232)
DIM = (150, 158, 170)
ACCENT = (240, 190, 90)


def side_color(side: str):
    return {"red": RED, "blue": BLUE, "green": GREEN}.get(side, NEUTRAL)


class View:
    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.skills = load_skills(DATA / "skills")
        self.book = load_tags(DATA / "tags")
        self.state = load_scenario(DATA / "scenarios" / f"{scenario}.json", DATA)
        begin_round(self.state, rng=__import__("random").Random(), book=self.book)
        begin_turn(self.state, self.book)

        active = self.active()
        self.selected: str | None = active.id if active is not None else None
        self.skill_index = 0
        self.hover_cell_pos: tuple[float, float] | None = None
        self.trail: list[tuple[tuple[float, float], tuple[float, float]]] = []
        self.message = ""
        self.message_timer = 0

        pygame.init()
        pygame.display.set_caption("战棋 · 自由移动原型")
        width = int(24 * SCALE + MARGIN * 2 + PANEL)
        height = int(24 * SCALE + MARGIN * 2 + 90)
        self.screen = pygame.display.set_mode((width, height))
        self.clock = pygame.time.Clock()
        self.font = self._font(15)
        self.font_big = self._font(19)
        self.font_small = self._font(12)

    # ---------- 工具 ----------

    @staticmethod
    def _font(size: int):
        path = pygame.font.match_font("microsoftyahei")
        if path:
            return pygame.font.Font(path, size)
        return pygame.font.SysFont(None, size + 2)

    def to_screen(self, xy: tuple[float, float]) -> tuple[int, int]:
        return (int(MARGIN + xy[0] * SCALE), int(MARGIN + xy[1] * SCALE))

    def to_world(self, screen_pos: tuple[int, int]) -> tuple[float, float]:
        return ((screen_pos[0] - MARGIN) / SCALE, (screen_pos[1] - MARGIN) / SCALE)

    def unit_at_screen(self, pos: tuple[int, int], radius_px: float = 14):
        for unit in self.state.units.values():
            if not unit.standing:
                continue
            if getattr(unit, "kind", "combatant") != "combatant":
                continue
            xy = unit_xy(self.state.board, unit)
            if xy is None:
                continue
            sx, sy = self.to_screen(xy)
            if math.hypot(pos[0] - sx, pos[1] - sy) <= radius_px:
                return unit
        return None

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
        unit = self.selected_unit()
        if unit is None or not unit.skill_ids:
            return None
        idx = min(self.skill_index, len(unit.skill_ids) - 1)
        return self.skills.get(unit.skill_ids[idx])

    def say(self, text: str) -> None:
        self.message = text
        self.message_timer = 150

    # ---------- 动作 ----------

    def try_move(self, world_pos: tuple[float, float]) -> None:
        unit = self.selected_unit()
        if unit is None:
            return
        if unit.id != self.active().id if self.active() else True:
            self.say("现在不是它的回合")
            return
        here = unit_xy(self.state.board, unit)
        result = actions.move_to(self.state, unit.id, world_pos[0], world_pos[1])
        if not result:
            self.say(result.reason)
            return
        self.trail.append((here, unit_xy(self.state.board, unit)))

    def try_attack(self, target) -> None:
        unit = self.selected_unit()
        skill = self.current_skill()
        if unit is None or skill is None or target is None:
            return
        if self.active() is not None and unit.id != self.active().id:
            self.say("现在不是它的回合")
            return
        base = sum(
            float(e.get("amount", 0))
            for e in skill.effects
            if e.get("op") == "damage_add" and float(e.get("amount", 0)) > 0
        )
        gap = distance_m(self.state, unit, target.cell)
        predicted = base * skill.power_scale(gap)
        result = actions.use_skill(
            self.state, unit.id, skill, target.cell, book=self.book
        )
        if not result:
            self.say(result.reason)
            return
        self.say(f"{skill.name}：{gap:.1f} 米，预计 {predicted:.1f} 伤害")

    def select_next(self) -> None:
        units = [u for u in self.state.units.values() if u.standing]
        if not units:
            return
        if self.selected in [u.id for u in units]:
            idx = [u.id for u in units].index(self.selected)
            self.selected = units[(idx + 1) % len(units)].id
        else:
            self.selected = units[0].id
        self.skill_index = 0

    def nudge(self, dx: float, dy: float) -> None:
        unit = self.selected_unit()
        if unit is None:
            return
        active = self.active()
        if active is not None and unit.id != active.id:
            self.say("现在不是它的回合")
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
        if nxt is not None:
            self.selected = nxt.id
            self.skill_index = 0
        else:
            self.selected = None
        self.trail.clear()
        if is_round_over(self.state):
            begin_round(self.state, rng=__import__("random").Random(), book=self.book)
            begin_turn(self.state, self.book)
            active = self.active()
            if active is not None:
                self.selected = active.id
                self.skill_index = 0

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

    def draw_range(self) -> None:
        unit = self.selected_unit()
        skill = self.current_skill()
        if unit is None or skill is None or skill.reach is None:
            return
        xy = unit_xy(self.state.board, unit)
        if xy is None:
            return
        cx, cy = self.to_screen(xy)
        radius = int(skill.reach * SCALE)
        overlay = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        for i in range(6, 0, -1):
            pygame.draw.circle(
                overlay, (90, 150, 220, 10), (cx, cy), int(radius * i / 6), 0
            )
        pygame.draw.circle(overlay, (120, 180, 240, 90), (cx, cy), radius, 2)
        self.screen.blit(overlay, (0, 0))
        label = self.font_small.render(
            f"{skill.name} 射程 {skill.reach:g}m", True, (150, 200, 245)
        )
        self.screen.blit(label, (cx + 8, cy - radius - 16))

    def draw_zones(self) -> None:
        overlay = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        for zone in self.state.units.values():
            if not zone.standing or getattr(zone, "kind", "combatant") != "zone":
                continue
            xy = unit_xy(self.state.board, zone)
            if xy is None:
                continue
            cx, cy = self.to_screen(xy)
            radius = int(zone.zone_radius * SCALE)
            if radius <= 0:
                continue
            if "lava" in zone.id:
                rgb = (215, 110, 60)
            elif "mud" in zone.id:
                rgb = (120, 110, 90)
            else:
                rgb = (120, 140, 170)
            pygame.draw.circle(overlay, (rgb[0], rgb[1], rgb[2], 46), (cx, cy), radius)
            pygame.draw.circle(overlay, (rgb[0], rgb[1], rgb[2], 120), (cx, cy), radius, 2)
            label = self.font_small.render(zone.name or zone.id, True, rgb)
            overlay.blit(label, (cx - label.get_width() // 2, cy - 10))
        self.screen.blit(overlay, (0, 0))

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
            if unit.id == self.selected:
                pygame.draw.circle(self.screen, ACCENT, (sx, sy), 17, 2)
            pygame.draw.circle(self.screen, (12, 14, 18), (sx, sy), 13)
            pygame.draw.circle(self.screen, color, (sx, sy), 11)
            name = self.font_small.render(unit.name or unit.id, True, TEXT)
            self.screen.blit(name, (sx - name.get_width() // 2, sy + 14))

    def draw_panel(self) -> None:
        left = int(MARGIN * 2 + 24 * SCALE)
        pygame.draw.rect(self.screen, (22, 24, 28), (left, 0, PANEL, self.screen.get_height()))
        x = left + 14
        y = 18
        active = self.active()
        head = f"第 {self.state.round_no} 轮"
        self.screen.blit(self.font_big.render(head, True, TEXT), (x, y))
        y += 30
        if active is not None:
            self.screen.blit(
                self.font.render(f"行动中：{active.name or active.id}", True, ACCENT), (x, y)
            )
            y += 24
            self.screen.blit(
                self.font.render(f"行动力 {active.ap:g} / {active.ap_max.value:g}", True, TEXT),
                (x, y),
            )
            y += 24
        else:
            self.screen.blit(self.font.render("（本轮结束）", True, DIM), (x, y))
            y += 24

        self.screen.blit(
            self.font_small.render("Tab 选人  方向键 1 米  Shift+方向 0.25 米", True, DIM),
            (x, int(self.screen.get_height()) - 108),
        )

        unit = self.selected_unit()
        if unit is None:
            self.screen.blit(self.font.render("点击一个单位", True, DIM), (x, y + 6))
            self._draw_message(x, y + 40)
            return

        y += 8
        self.screen.blit(
            self.font.render(f"{unit.name or unit.id}（{unit.id}）", True, TEXT), (x, y)
        )
        y += 22
        self.screen.blit(
            self.font_small.render(
                f"抗性 {unit.resist.value:g}   伤害 {unit.total_damage(None):g}", True, DIM
            ),
            (x, y),
        )
        y += 26

        for i, sid in enumerate(unit.skill_ids):
            skill = self.skills.get(sid)
            if skill is None:
                continue
            mark = "▶" if i == min(self.skill_index, len(unit.skill_ids) - 1) else " "
            color = ACCENT if mark.strip() else TEXT
            reach = f"{skill.reach:g}m" if skill.reach else "相邻"
            self.screen.blit(
                self.font.render(f"{mark} {i + 1}. {skill.name}  {skill.ap_cost}AP  {reach}", True, color),
                (x, y),
            )
            y += 22

        hovered = self.hovered_unit()
        if hovered is not None and hovered.id != unit.id:
            skill = self.current_skill()
            if skill is not None:
                gap = distance_m(self.state, unit, hovered.cell)
                base = sum(
                    float(e.get("amount", 0))
                    for e in skill.effects
                    if e.get("op") == "damage_add" and float(e.get("amount", 0)) > 0
                )
                dmg = base * skill.power_scale(gap)
                chance = death_probability(
                    hovered.total_damage(None) + dmg, hovered.resist.value
                )
                y += 6
                self.screen.blit(self.font_small.render("目标预估", True, DIM), (x, y))
                y += 18
                for line in (
                    f"距离 {gap:.1f} 米",
                    f"伤害 {dmg:.1f}（{skill.power_scale(gap):.0%} 威力）",
                    f"斩杀率 {chance:.1%}",
                ):
                    self.screen.blit(self.font.render(line, True, TEXT), (x, y))
                    y += 20

        self._draw_message(x, self.screen.get_height() - 60)

    def _draw_message(self, x: int, y: int) -> None:
        if self.message_timer <= 0:
            return
        self.message_timer -= 1
        self.screen.blit(self.font.render(self.message, True, ACCENT), (x, y))

    def hovered_unit(self):
        if self.hover_cell_pos is None:
            return None
        return self.unit_at_screen(self.hover_cell_pos)

    # ---------- 主循环 ----------

    def frame(self) -> None:
        self.screen.fill(BG)
        self.draw_board()
        self.draw_zones()
        self.draw_trail()
        self.draw_range()
        self.draw_units()
        self.draw_panel()

    def run(self, autotest: bool = False) -> None:
        running = True
        frames = 0
        while running:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        running = False
                    elif event.key == pygame.K_SPACE:
                        self.end_turn()
                    elif event.key in (pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4):
                        self.skill_index = event.key - pygame.K_1
                    elif event.key == pygame.K_TAB:
                        self.select_next()
                    elif event.key in (
                        pygame.K_LEFT,
                        pygame.K_RIGHT,
                        pygame.K_UP,
                        pygame.K_DOWN,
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
                    self.hover_cell_pos = event.pos
                elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    hit = self.unit_at_screen(event.pos)
                    if hit is not None and hit.side == "red":
                        self.selected = hit.id
                        self.skill_index = 0
                    elif hit is not None:
                        self.try_attack(hit)
                    else:
                        self.try_move(self.to_world(event.pos))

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
            print(f"  {unit.id:3s} {unit.name:6s} cell={unit.cell} pos={unit.pos} ap={unit.ap:g}")
        me = self.state.units.get("r1")
        if me is not None:
            here = unit_xy(self.state.board, me)
            print("r1 位置(米):", tuple(round(v, 2) for v in here))
            far = (here[0] + 5.0, here[1])
            res = actions.move_to(self.state, "r1", *far)
            print("尝试走 5 米:", res.ok, res.reason or "成功")
            print("走完 pos:", tuple(round(v, 2) for v in unit_xy(self.state.board, me)), "ap:", me.ap)
            res2 = actions.move_to(self.state, "r1", far[0] + 3.0, far[1])
            print("再走 3 米:", res2.ok, res2.reason)


def main() -> None:
    scenario = sys.argv[1] if len(sys.argv) > 1 else "field"
    autotest = os.environ.get("VIEW_AUTOTEST") == "1"
    if autotest:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    view = View(scenario)
    view.run(autotest=autotest)


if __name__ == "__main__":
    main()
