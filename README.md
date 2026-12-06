# 棋盘战棋（board-game）

不定形图棋盘上的回合制战棋。核心机制：**没有血条，只有伤害积累 + 斩杀概率**。

规则引擎是纯 Python，不含任何显示层；文本界面只是它的一个客户端。

## 跑起来

```powershell
cd E:\Games\board-game
python play.py            # 默认场景 data/scenarios/demo.json
python play.py demo1      # 指定别的场景
```

没有第三方依赖，标准库跑得动。

## 命令

| 命令 | 作用 |
|---|---|
| `h` | 帮助 |
| `b` | 重画棋盘 |
| `u` | 单位详情（模板、技能、标签） |
| `m <格>` | 当前单位移动到相邻格，例：`m c07` |
| `s <技能> <格>` | 施放技能，例：`s fire_slash c03` |
| `t <技能>` | 只列出该技能能打的格，不施放 |
| `d <技能>` | 打印 距离→威力→伤害→斩杀率 的表（距离衰减） |
| `e` | 结束当前单位行动 |
| `r` | 本轮走完后开下一轮 |
| `z` | 撤销上一步 |
| `q` | 退出 |

## 界面怎么读

```
 格   地形    单位           相邻格                   地块标签
 c05  river   骷髅兵甲[5AP]  c06 c09 c10 c13 c14      激流
 c06  grass   骷髅兵乙[5AP]  c01 c02 c03 c05 ...      易燃物
```

- **棋盘表**：这一局有哪些格、谁站在哪、相邻关系、地块标签
- **单位行**：`AP / 抗性 / 伤害积累 / 斩杀率` —— 这四个数是决策的全部依据
- **当前单位**：可移动格、每个技能的花费与可打目标
- **日志**：每次动作后打印，含掷骰结果（如 `失能概率 8%，掷出 65 / 100 → 仍在战斗`）

斩杀率公式在 `engine/checks.py`：`p = D/100 × 2^(−R/50)`，D 是伤害积累、R 是抗性。

## 跑测试

```powershell
python -B -m unittest discover -s tests -t . -q    # 139 条
python -B tools/check_content.py                   # 数据体检，0 ERROR 才算干净
```

`-B` 表示不写 `__pycache__`。

## 目录

```
play.py     文本界面（唯一的人机入口；不含规则）
engine/     规则引擎：棋盘、角色、标签、技能、效果、判定、回合、日志、撤销
data/       全部 JSON：地图 / 技能 / 标签 / 单位 / 派系 / 场景 / 图片
tests/      unittest 用例
docs/       设计文档，先看 docs/00-index.md
tools/      辅助脚本：gen_map.py 生成地图，check_content.py 数据体检
```

## 改数据的入口

| 想改什么 | 改哪 |
|---|---|
| 棋盘形状 | `data/maps/*.json` |
| 角色数值 | `data/units/*.json` |
| 技能效果 | `data/skills/*.json`（`effects` 是一串 op） |
| 标签行为 | `data/tags/*.json`（`turn_start` / `on_incoming_skill` / `reactions`） |
| 一局怎么摆 | `data/scenarios/*.json` |
| 派系 | `data/factions/*.json` |

> **改 `data/tags/` 或 `data/units/` 之后要重启 `play.py`**——这两张表在启动时加载一次。
> 改地图/场景不用重启。

## 关于被删掉的浏览器界面

2026-12-06 删除了 `web/`（原生 HTML/SVG 前端）和 `server.py`（本地 HTTP 服务）。

- 原因：交互层要换掉，浏览器不再是目标平台
- **引擎、数据、测试一行没动**，`engine/` 从来不含任何 Web 依赖
- 想看旧代码：`git show d4dfa62:web/app.js`、`git show d4dfa62:server.py`

## 三条工程原则

1. **规则与数据分离**：数值、技能、标签、地图全在 `data/*.json`，改内容不改代码
2. **判定全在 Python**：界面只负责显示和收键盘
3. **随机可复现**：所有随机都走可注入种子的随机源

## 武器曲线（距离衰减）

技能可以带 `reach`（有效射程，米）和 `flat`（满伤区占比），`curve` 决定衰减形状：

| curve | 形状 | 用在哪 |
|---|---|---|
| `linear` | 直线下降 | 投掷、法术（中庸） |
| `soft` | 先慢后快 | 弓（远段保得住威力） |
| `sharp` | 先快后慢 | 剑尖 / 枪尖（一超出强剑身就泄力） |

在文本界面里用 `d <技能>` 看任意技能的"距离 → 威力 → 伤害 → 斩杀率"表。

坐标单位约定：**1 米 = 100 像素**（`engine/geometry.py` 的 `PIXELS_PER_METER`）。
`data/maps/field.json` 是按这个约定画的 24×24 米竞技场（12×12 格，格距 2 米）。
## 依赖

| 部分 | 需要什么 |
|---|---|
| `engine/`、`play.py`（文本界面） | **只用标准库**，不需装任何包 |
| `view.py`（图形界面，待做） | `pygame`：`python -m pip install -r requirements.txt` |

架构上刻意保持这个边界：**引擎不依赖渲染**，渲染可以随时换掉。