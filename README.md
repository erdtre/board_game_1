# 棋盘战棋（board-game）

不定形图棋盘上的回合制战棋。规则引擎是纯 Python，前端只负责画和收点击。

## 跑起来

```powershell
cd code\board-game
python server.py
```

然后浏览器打开 <http://127.0.0.1:8123/>。

换端口：`python server.py 9000`。

> 不需要安装任何第三方包。服务器用标准库 `http.server`。

## 跑测试

```powershell
cd code\board-game
python -B -m unittest discover -s tests -t . -v
```

`-B` 表示不写 `__pycache__`（工作区带 Low IL 标记，少写文件少惹麻烦）。

## 目录

```
engine/     规则引擎（无第三方依赖、无 Web 依赖）
  board.py      棋盘：图结构、邻接、BFS 距离
  unit.py       角色：Stat / TagRef / 模板与实例
  state.py      整局状态（含地块标签、日志、派系）
  journal.py    动作日志：前值 → 后值
  tags.py       标签定义（data/tags/*.json）
  hooks.py      钩子编排：回合开始/结束时跑哪些标签
  modifiers.py  参数修正：目标标签改写技能数值
  turn.py       回合：行动顺序、推进、行动力刷新
  skill.py      技能：加载与目标校验
  effects.py    op 注册表与效果链执行
  actions.py    动作：移动、施法
  checks.py     失能判定：失能概率、掷骰
  factions.py   派系与胜负
  scenario.py   场景：地图 + 派系 + 摆位 → 初始状态
data/       全部是 JSON，改数值不用改代码
  maps/ skills/ tags/ units/ factions/ scenarios/ images/
web/        前端（原生 HTML/CSS/ES module，无构建链）
tests/      unittest 用例
docs/       六份设计文档，先看 00-index.md
server.py   本地服务器 + JSON 接口
tools/      辅助脚本（gen_map.py 生成不规则地图）
```

## 地图

两张图，用途不同：

| 文件 | 形状 | 用途 |
|---|---|---|
| `data/maps/test_map.json` | 6 个规整矩形 | 单元测试的夹具。规整形状让"a→d 是两步"这种断言一眼能验 |
| `data/maps/voronoi_map.json` | 12 个不规则多边形（4–7 边） | 界面演示。Voronoi 切分，严丝合缝、相邻关系可算 |

重新生成不规则图：

```powershell
python tools\gen_map.py          # 4×3 = 12 格
python tools\gen_map.py 5 4      # 5×4 = 20 格
```

生成逻辑：抖动网格撒种子点 → 每个格取"离该种子最近的那片区域"（半平面裁剪）→
共享两个以上顶点即相邻。种子固定，所以每次生成结果一致。

## 改数据的入口

| 想改什么 | 改哪 |
|---|---|
| 棋盘形状 | `data/maps/*.json`（每个格一个多边形 + 邻接表） |
| 角色数值 | `data/units/*.json` |
| 技能效果 | `data/skills/*.json`（`effects` 是一串 op） |
| 标签行为 | `data/tags/*.json`（`turn_start` / `on_incoming_skill` 钩子） |
| 一局怎么摆 | `data/scenarios/*.json` |
| 派系 | `data/factions/*.json` |

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前局面（已算好的显示值） |
| POST | `/api/moves` | `{"unit_id"}` → 这一格能走到的相邻空格 |
| POST | `/api/targets` | `{"caster_id","skill_id"}` → 当前技能的合法目标格 |
| POST | `/api/move` | `{"unit_id","dest"}` |
| POST | `/api/skill` | `{"caster_id","skill_id","target_cell"}` |
| POST | `/api/turn` | `{"op":"start_round"}` / `{"op":"end_turn"}` |
| POST | `/api/undo` / `/api/redo` | 撤销 / 重做一步（整份快照，栈深 60） |
| POST | `/api/reset` | 重开 demo 场景 |
| GET | `/assets/...` | `data/` 下的图片 |

## 怎么玩

1. 点「开始回合」：排出行动顺序、行动力回满、第一个角色回合开始（持续伤害在这时结算）
2. 点棋子：相邻空格变绿，点绿格移动（1 行动力）
3. 点技能按钮：合法目标变红，点红格施放；按 Esc 取消
4. 点「结束行动」推进到下一个角色；一轮走完自动收尾（地块标签倒计时）
5. 点错就撤销：底栏按钮，或 Ctrl+Z / Ctrl+Shift+Z

数值、能不能走、能不能打、判定概率**全在服务端算**，前端只负责画和收点击。
