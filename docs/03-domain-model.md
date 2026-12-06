# 03 领域模型与数据结构

- 状态：草案 v0.1。字段名可能微调，**结构**已基本定。
- 命名约定见第 6 节，未定项 `(OQ-15)`

## 1. 实体清单

| 实体 | 类 | 说明 |
|---|---|---|
| 棋盘 / 格 | `Board` / `Cell` | 图结构，格是节点 |
| 角色模板 | `UnitTemplate` | 原型数据 |
| 角色 | `Unit` | 棋盘上的实例，持有"当前"数值 |
| 技能 | `Skill` | 纯数据，被角色引用 |
| 标签 | `Tag` | 纯数据，可挂角色、可在技能上出现 |
| 效果 | `Op` | 字典，不是类：`{"op": "damage_add", ...}` |
| 状态 | `GameState` | 棋盘 + 所有角色 + 回合状态，可整体序列化 |
| 派系 | `Faction` | 只记 id、名称、颜色。**没有敌对矩阵**（关系不参与判定） |

**注意**：伤害积累、死亡抗性、先攻值、行动力**不各建一个类**，统一是 `Stat`。理由见 `04-mechanics.md`。

## 2. Board / Cell

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | str | ✔ | 唯一标识 |
| `label` | str | | 显示名（如"北境"） |
| `polygon` | `[[x,y], ...]` | ✔ | 绘制用多边形顶点（SVG 坐标） |
| `center` | `[x,y]` | ✔ | 棋子摆放点；也用于点选兜底 |
| `neighbors` | `[cell_id]` | ✔ | 相邻格。**双向关系，载入时校验一侧存在即补全另一侧** |

`Board`：`{id, name, cells: {id: Cell}}`，提供 `neighbors()`、`distance(a,b)`（BFS，不可达返回 `None`）。

## 3. UnitTemplate / Unit

### 3.1 模板

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` / `name` | str | |
| `image` | str | 图片相对路径 |
| `initiative` | int | 先攻值 |
| `resist` | int | 死亡抗性 0–100 |
| `ap_max` | int | 行动力上限 |
| `damage` | `{类型: int}` | 初始伤害积累，通常全 0 |
| `tag_ids` | `[str]` | 初始角色标签 |
| `skill_ids` | `[str]` | 可用技能 |

### 3.2 实例

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 实例唯一 id（不是模板 id） |
| `template_id` | str | 来源模板 |
| `name` | str | 显示名，可改（如"骷髅兵甲"） |
| `side` | str | 阵营 `(OQ-07)` |
| `cell` | str \| null | 所在格；失去战斗能力后按 `(OQ-09)` 决定是否清空 |
| `damage` | `{类型: int}` | 当前伤害积累 |
| `resist` | int | 当前死亡抗性 |
| `ap` / `ap_max` | int | 当前 / 上限 |
| `initiative` | int | 当前先攻（可被标签修正） |
| `tags` | `[{id, params?, duration?}]` | 当前标签。带参数、带剩余回合 |
| `skill_ids` | `[str]` | 当前可用技能（含被技能授予的） |
| `alive` | bool | |

**模板 → 实例**是复制，不是引用：改了实例不影响模板，反之亦然。

## 4. Skill

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` / `name` | str | |
| `tag_ids` | `[str]` | 技能标签。决定触发哪种判定、受哪些角色标签影响 |
| `ap_cost` | int | 行动力消耗 |
| `target_kinds` | `[str]` | `self` / `other` / `empty` 的子集 |
| `range` | int | 图距离。`0` 表示只能自身/同格 |
| `effects` | `[Op]` | 效果链，顺序执行 |
| `desc` | str | 说明文字，可含标签引用 |

每回合能用几次 → `(OQ-19)`

**目标校验顺序**（`engine/skill.py`）：存活 → 行动力 → 目标格存在 → 目标种类 → 距离 → 空地相邻。
种类排在距离之前：种类不符是"这技能根本不干这事"（定性），距离不够是"够不着"（定量），定性先报。

## 5. Tag

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` / `label` | str | 标识 / 显示名 |
| `stackable` | bool | 是否可叠层 `(OQ-11)` |
| `params` | dict | 该标签携带的参数（如中毒的每回合伤害） |
| `hooks` | dict | 触发钩子，见下 |
| `duration_default` | int \| null | 默认持续回合，null 为永久 |
| `priority` | int | 修正器排序用，小的先算 |
| `scale_by_stacks` | bool | 钩子是否按层数重复执行（中毒开启） |

钩子目前预留三种：`turn_start`、`turn_end`、`on_incoming_skill`。每种都是一串 Op。

## 6. Op（效果原子操作）

| op | 参数 | 作用 |
|---|---|---|
| `damage_add` | `type`, `amount` | 目标某类型伤害积累增减（`amount` 可负） |
| `resist_add` | `amount` | 死亡抗性增减，自动截断 0–100 |
| `stat_set` | `stat`, `value` | **直接把数值设成指定值**（改基础值，永久）。支持 `resist` / `initiative` / `ap_max` |
| `ap_add` | `amount` | 行动力增减，截断 0–`ap_max` |
| `tag_add` | `tag`, `params?`, `duration?` | 给目标加标签 |
| `tag_remove` | `tag` | 移除标签 |
| `cell_tag_add` | `selector`, `tag`, `params?`, `duration?` | 给格加地块标签。`selector`：`self_cell` / `adjacent` / `range:n` |
| `death_check` | `rule` | 执行失能判定，引用判定规则 id |
| `grant_skill` | `skill_id` | 目标临时获得技能 |
| `stat_modifier` | `stat`, `kind`, `value`, `duration?` | 挂一条数值修正器 |
| `log` | `text` | 写一条日志（调试/演出用） |

新增 op 只需注册一个处理器，不动核心代码。

## 7. 命名规范（建议，待 OQ-15 确认）

- **id 一律 ASCII + 下划线**，中文只出现在 `label`/`name` 里。
  理由：JSON 键、代码常量、日志、URL 都能直接用；中文 id 在调试时容易和显示文本混淆。
- 伤害类型 id：`physical` / `mind` / `fire` / `poison` / ……（中文显示名另配）
- 标签 id：`execution`(处决) / `mind_shatter`(心灵破碎) / `undead`(亡灵) / `poisoned`(中毒)

## 8. 数据文件布局

```
data/
  maps/      test_map.json, ...
  units/     skeleton.json, ...
  skills/    execution_strike.json, ...
  tags/      poison.json, execution.json, ...
  images/    skeleton.png, ...
save/        slot1.json, ...
```

## 9. JSON 示例

### 9.1 地图（4 格，含一个不可达组合）

```json
{
  "id": "test_map",
  "name": "测试图",
  "cells": [
    {"id": "a", "label": "北境", "polygon": [[0,0],[100,0],[80,80],[10,80]], "center": [45,40], "neighbors": ["b","c"]},
    {"id": "b", "label": "中庭", "polygon": [[100,0],[200,0],[200,80],[80,80]], "center": [145,40], "neighbors": ["a"]},
    {"id": "c", "label": "南岸", "polygon": [[10,80],[80,80],[60,160],[0,160]], "center": [37,120], "neighbors": ["a"]},
    {"id": "d", "label": "孤岛", "polygon": [[300,0],[380,0],[380,70],[300,70]], "center": [340,35], "neighbors": []}
  ]
}
```

`d` 与任何格不相邻 → `distance(a,d) == None`，正好用来测"不可达"。

### 9.2 角色

```json
{
  "id": "skel_1",
  "template_id": "skeleton",
  "name": "骷髅兵甲",
  "side": "red",
  "cell": "c",
  "damage": {"physical": 24, "poison": 3},
  "resist": 20,
  "ap": 3, "ap_max": 3,
  "initiative": 7,
  "tags": [{"id": "undead"}],
  "skill_ids": ["execution_strike"],
  "alive": true
}
```

### 9.3 技能

```json
{
  "id": "execution_strike",
  "name": "断魂一击",
  "tag_ids": ["execution", "physical"],
  "ap_cost": 2,
  "target_kinds": ["other"],
  "range": 1,
  "effects": [
    {"op": "damage_add", "type": "physical", "amount": 15},
    {"op": "death_check", "rule": "execution"}
  ],
  "desc": "近身斩击，随后强制进行一次失能判定。"
}
```

### 9.4 标签

```json
{
  "id": "poisoned",
  "label": "中毒",
  "stackable": true,
  "params": {"per_turn": 3},
  "duration_default": 3,
  "hooks": {
    "turn_start": [{"op": "damage_add", "type": "poison", "amount": 3}]
  }
}
```

```json
{
  "id": "execution",
  "label": "处决",
  "stackable": false,
  "hooks": {},
  "duration_default": null
}
```

## 10. 地块标签（GAP-03 追加）

地块也能带标签，但**不进 `Board`**。

| 决定 | 理由 |
|---|---|
| `Board` 只存地形，构造后不可变 | 地图 JSON 是可复用资产。一局游戏把地图写脏了就没法开第二局 |
| 地块标签存 `GameState.cell_tags: {cell_id: [Tag]}` | 属于"这一局的状态"，撤销 = 回滚 state，不用碰地图 |
| 地块标签与角色标签同构（同 id 空间、同钩子结构） | 不为地块另造一套标签语义 |

差别只在**作用对象**：角色标签作用于自己，地块标签作用于**站在该格的角色**。

数据形状：

```json
{
  "cell_tags": {
    "d": [{"id": "flame_field", "params": {"per_turn": 5}, "duration": 3}]
  }
}
```

```json
{
  "id": "flame_field",
  "label": "火海",
  "stackable": false,
  "duration_default": 2,
  "hooks": {
    "turn_start": [{"op": "damage_add", "type": "fire", "amount": 5}]
  }
}
```

结算：回合开始时遍历有标签的格 → 取该格上的角色（一格一角色）→ 依次跑标签的 `turn_start` 钩子。
地块标签能否叠层、以及"同一格多人"（现在规则不支持）如何处理，留待需要时再说。

## 11. 动作日志（DEC-12）

挂在 `GameState.journal`，随存档走。一条记录：

| 字段 | 说明 |
|---|---|
| `round_no` | 第几轮 |
| `kind` | `action`（动作头）/ `effect`（op 明细）/ `check`（判定）/ `turn` / `system` |
| `actor` / `action` / `target` | 谁、做什么、对哪格或哪个角色 |
| `op` | 效果名，动作头为空 |
| `before` / `after` | **前值 → 后值**，中间值全记 |
| `note` | 人话说明，可直接显示 |
| `detail` | 附加参数（伤害类型、层数、掷骰…） |

两层结构：先一条 `action` 头（"骷髅兵甲 使用 断魂一击 → b 格，消耗 2 行动力"），
再若干条 `effect`（"物理伤害 24 → 39"）。前端可以只渲染头，展开才看明细。

日志随快照一起回滚，所以撤销之后不会残留"已经撤销的动作"。

## 12. 派系（DEC-13/14/15）

| 字段 | 说明 |
|---|---|
| `id` / `name` / `color` | 标识、显示名、显示色 |

**没有 `hostile_to`**。因为技能不区分敌我、关系也不变，敌对关系不参与任何判定，
留着就是死数据。将来要加 AI 行为或"只能打敌对"时再加。

存 `GameState.factions`（可存档）。场景里没定义派系时，退化成"棋盘上出现过的 side"。

胜负：`outcome(state) -> str | None` = 最后一个还有活人的参战派系。
少于两个参战派系时永远返回 `None`（单方场景不该一开局就获胜）。

**平民不是派系**（DEC-16）。"村民"这种身份属于角色模板（名字、标签、数值），
阵营仍然是某个既有派系——比如"被卷入战场的别国平民"就挂在入侵方名下。
想让他离场，用「溃逃」技能：先把死亡抗性设为 0（`stat_set`），再堆 100 点 `rout` 伤害，
然后做一次 `rout` 判定——抗性为 0 时失能概率正好是 100%，必定离场。
