# 交接文档（HANDOFF）

> 这是**这个项目**的交接。通用协作协议在 `E:\Games\AGENTS.md`（跨项目），项目骨架在 `E:\Games\` 根目录。
> 每次工作结束更新这里：做完什么 / 为什么 / 卡在哪 / 下次从哪开始。

- 最后更新：**2026-12-08**
- 当前提交：`992993a`（最新提交见 `git log --oneline -1`）
- 仓库：`E:\Games\board-game`（GitHub `erdtre/board_game_1`）
- 测试：**272 条单测全过**｜`tools/check_content.py` **ERROR 0 / WARN 0**
- 规模：154 个受版本管理的文件｜技能 13｜标签 36｜单位模板 15｜地图 3｜场景 3

---

## 0. 三十秒摘要

**不定形图棋盘上的回合制战棋，核心机制是"没有血条，只有伤害积累 + 斩杀概率"。**

**现在能做的**：

- **单位**在 24×24 米场地上**自由移动**（无格子），伤害按方向/距离衰减
- **红方由人操作**，蓝/绿单位由 **AI** 自动行动（会补刀、会自保、会用范围技能和召唤）
- **地块也是单位**：有自己的回合、自己的光环（进入即上标签、到期/回合续期），
  会被伤害积累**打坏**（`on_death` 决定它变成什么），也会被**推/拉**（位移抗性 100% 表示纹丝不动）
- **克制/免疫**走标签 + `on_incoming_skill`：例「火焰之躯」火 ×0、冰 ×2.0、土 ×1.0
- **胜负按玩家视角判**：红方全灭 = 输，清场 = 赢（D11）
- 文本界面能**存/读档**（`save`/`load`），图形界面 `F5`/`F9`

**下一步**（详见 §7.10）：`tools/gen_map.py` 还在写已废弃的 `cell.tags`；存档版本待升到 3；之后等你定大版本方向。

> 2026-12-08 这一天：AI、存档、光环、地块耐久、范围、推拉、召唤、UI 一批全部落地；
> 格子标签体系被整体删除，地块统一成"带光环的单位"。

---

## 1. 怎么跑

```powershell
cd E:\Games\board-game

python view.py field      # 图形界面（需要 pygame 2.6.1）
python play.py field      # 文本界面（只要标准库）

python -B -m unittest discover -s tests -t . -q     # 272 条
python -B tools/check_content.py                    # 数据体检
```

`view.py` 操作：`0` 移动模式｜`1–4` 选技能｜方向键走 1 米（`Shift`+方向 0.25 米）｜空格换人｜`Tab` 查看｜`F5`/`F9` 存/读档｜`ESC` 退出

`play.py` 存档命令：`save [名字]` / `load [名字]`（默认 `quick`，落在 `save/名字.json`，已加进 `.gitignore`）

---

## 2. 最近做了什么

### 2026-12-08：人机单位（AI）

按用户当面的两个决定落地：**side 不同即敌对，neutral 不参与**、**玩家控 red，其余全交给 AI**。

| 文件 | 改动 |
|---|---|
| `engine/ai.py`（新，283 行） | `is_ai_controlled` / `enemies_of` / `nearest_enemy` / `pick_shot` / `ideal_range` / `step_toward` / `take_turn`（一个单位最多两个动作） |
| `tests/test_ai.py`（新，18 条） | 敌我规则、选招、走位、越权调用、动作数上限 |
| `play.py` | `Game.run_ai()`，主循环每轮开头自动跑完连续的非玩家回合 |
| `view.py` | `View.run_ai_turns()`，`__init__` 和空格结束回合后各调一次 |
| `data/skills/`（5 个文件） | 补 `death_check`（D10），见下 |

决策：**AI 动作不进 `history`**（撤销是给玩家用的，应退回玩家上一个动作）。
`take_turn` **不推进回合**，推回合仍走 `end_turn`/`begin_turn`——日志、撤销、轮次结算一条都不变。

同一会话里还按用户拍板补了数据（D10）：`fire_slash` / `flame_bolt` / `great_slash` /
`lightning_bolt` / `spear_thrust` 各加一条 `{"op": "death_check", "rule": "execution"}`。
理由见 §6.3 —— 之前 AI 连打 7 轮、伤害积累 600 也打不死人，"斩杀率 100%"永远不结算。

然后按用户第二句话改了胜负条件（D11）：

| 文件 | 改动 |
|---|---|
| `engine/factions.py` | `outcome()` 改成玩家视角（`"win"`/`"lose"`/`None`）；`PLAYER_SIDE` / `NEUTRAL_SIDE` 挪到这里当唯一来源 |
| `engine/ai.py` | 改为从 `factions` 取 `PLAYER_SIDE`/`NEUTRAL_SIDE`，不再自己写 `"red"` |
| `play.py` | AI 走完立刻判胜负，打印「你赢了 —— 红方清场」/「你输了 —— 红方全灭」 |
| `view.py` | 棋盘中央挂胜负横幅；分出胜负后**不再接受走位/出手**，只认 ESC |
| `tests/test_checks_factions.py` | 6 条 outcome 测试按新规则改写，另加"场景里没有红方不判胜负" |

再后来把**存档 / 读档接进了两个界面**（§7.6 第 1 项）：

| 文件 | 改动 |
|---|---|
| `play.py` | `save [名字]` / `load [名字]`；`Game.save_path()` 过滤文件名（挡 `../` 和 Windows 非法字符）；读档后重置 `history`、补跑幂等的 `begin_turn`、打印存档里最后 5 条日志 |
| `view.py` | `F5` 存 / `F9` 读（单槽 `save/quick.json`），读档后清 trail、跑一次 `run_ai_turns`（存档可能停在 AI 回合）、重算胜负横幅 |
| `tests/test_save_load.py`（新，10 条） | 往返一致（轮次/单位/棋盘/日志）、存档自包含棋盘、缺档报错、坏档报错、读档后能继续打 |
| `.gitignore` | 忽略 `save/*.json` 与 `save/_test_tmp/` |

> 测试目录为什么不用 `tempfile`：本机沙箱不允许在 DSH 临时目录里建子目录、也删不掉（`WinError 5`），
> 所以测试借用工作区的 `save/_test_tmp/`，跑完删除。

接着做 §7.6 的第 2、4 项，各配一个技能：

| 文件 | 改动 |
|---|---|
| `engine/tags.py` | `HOOK_TIMINGS` 加 `on_expire`；写明"到期 ≠ 被移除" |
| `engine/hooks.py` | 新增 `run_expire()`：到期按 **1 次**结算（层数已随标签消失），不乘层数 |
| `engine/turn.py` | `end_turn` 在 `tick_tags()` 之后调 `run_expire` |
| `engine/effects.py` | 新 op `damage_remove`：不写 `type` 就减**总伤**（从积累最多的类型开始扣） |
| `data/skills/shield_wall.json`（新） | 「盾墙」2AP，自己 → `armored`（抗性 +15 / 2 回合） |
| `data/skills/heal_wounds.json`（新） | 「治疗术」2AP，自己或相邻一个单位 → 减 8 点总伤害积累 |
| `data/tags/armored.json` | 加 `on_expire`：`log`「护甲碎裂，抗性回落」 |
| `data/units/sword_shield.json`、`data/scenarios/field.json` | r1 的技能表加这两招（不然玩家在 `field` 里按不出来） |
| `tools/check_content.py` | `OP_SCHEMA` 补 `damage_remove`（否则体检报 W-PARAM） |
| `tests/test_shield_heal.py`（新，16 条） | 到期触发/不触发、不乘层数、减总伤、不改负、两个技能 |

再把 `on_expire` 补到**地块标签**（对称，2026-12-08）：

| 文件 | 改动 |
|---|---|
| `engine/hooks.py` | 新增 `run_cell_expire()`：对站在该格的每个角色各跑一次；没人站着就跑一次、`target_unit=None` |
| `engine/turn.py` | `end_round(state, book=None)` 在倒计时后跑地块标签的 `on_expire` |
| `data/tags/burning_ground.json` | 载体：燃烧地表到期打「火熄了」 |
| `play.py` / `view.py` | **接上 `end_round`**——原来界面从不调用它，地块标签在真实对局里永远不会到期（见 §8 ⑨） |
| `tests/test_shield_heal.py` | 再 +6 条（占位/无人/多人/幂等/纯净模式/真实标签） |

再做 §7.6 第 7 项（`summon` / `despawn`）：

| 文件 | 改动 |
|---|---|
| `engine/summon.py`（新） | `spawn()`（落点 + `MIN_UNIT_GAP` 检查 + 日志；**2026-12-08 改为插到召唤者后面**，本回合接着行动）、`despawn()`（删单位、清 `turn_order`、修 `turn_index`） |
| `engine/geometry.py` | `MIN_UNIT_GAP` 挪到这里（`summon` 要用，而它不能 import `actions`，否则成环）；`actions` 转发保持老名字可用 |
| `engine/effects.py` | `EffectContext.templates`；新 op `summon`（`template`/`side`/`at`/`offset`）和 `despawn`（`target`） |
| `engine/actions.py` | `use_skill(..., templates=...)` |
| `data/skills/raise_dead.json`（新） | 「亡者复生」3AP，在自己身边 0.8 米处召一个骷髅兵 |
| `play.py` / `view.py` | 传 `templates`；捕获 `EffectError`/`SummonError` 并**回滚**（原来失败时只 `history.undo()` 但没赋回 `self.state`，等于没回滚——顺带修了，见 §8 ⑩） |
| `tools/check_content.py` | `OP_SCHEMA` 补 `summon`/`despawn` |
| `tests/test_summon.py`（新，19 条） | 生成/间距/离场清索引/召唤技能/无模板报错/**插到召唤者后面** |

再按你 2026-12-08 的两条设计改了**区域的回合语义**：

| 决定 | 实现 |
|---|---|
| 区域**占行动顺序**（不再每轮开场统一跑） | `turn.order_and_rolls` 让 `kind in ("combatant","zone")` 都参与排序；`begin_round` 不再调 `run_zones` |
| **同 patch 共用一个行动槽** | `Unit.patch` 字段；排序键 `(-先攻, 类, patch, id)`，同 patch 必然相邻；`end_turn` 结算完跳过同片其余成员 |
| 区域不掷骰 | 排序时区域用自己的先攻值，不参与 `roll_initiative` |
| 同先攻 → 战斗员先动 | 排序键里类别的 `0/1` 区分（这是新规则） |

| 文件 | 改动 |
|---|---|
| `engine/unit.py` | 新字段 `patch`（序列化进存档） |
| `engine/turn.py` | 排序纳入区域；去掉 `begin_round` 里的 `run_zones`；`end_turn` 跳过同 patch 成员 |
| `engine/zones.py` | `run_zones` 换成 `take_turn`（整片结算）+ `patch_members`；模块说明重写 |
| `engine/scenario.py` | 场景单位支持 `"patch"` |
| `data/scenarios/field.json` | 三个区域各给了一个 patch（`mud` / `lava` / `cliff`） |
| `play.py` / `view.py` | 自动回合循环里加"地块结算"分支（它没有选择，自动过） |
| `tests/test_zone_turn.py`（新，9 条） | 进顺序、同片相邻、平手先战斗员、不掷骰、整片一槽、范围结算、轮初不结算 |

最后按你 2026-12-08 的说法把**光环抬成所有单位的能力**（"地块单位 = 一个带光环的角色单位"）：

| 文件 | 改动 |
|---|---|
| `engine/unit.py` | 新 `Aura(radius, effects, label)`；`UnitTemplate.auras` / `Unit.auras` 取代 `zone_radius`+`zone_effects`（旧写法仍能读，自动合成一条光环）；`parse_auras()` |
| `engine/auras.py`（原 `zones.py`） | `refresh_auras`（拥有者回合续期）+ **`on_moved`（进入即上标签，双向）** |
| `engine/turn.py` | `begin_turn` 里续期（幂等：`turn_started_for` 挡住重复） |
| `engine/actions.py` | `move_to` / `move` 都结算进入光环；`move()` 顺手补上 `unit.pos`（原来只改 cell，位置会飘）；地块移动不再受 0.7 米间距限制 |
| `engine/summon.py` | 召唤物"凭空出现"也算进入光环；地块不挡召唤点 |
| `data/units/*_field.json` | 三个地块模板改用 `auras`，效果加 `"refresh": true` |
| `tests/test_aura_turn.py` | 12 条回合/顺序 + **6 条进入光环**测试 |

再按 §7.9 做掉第 1 步（统一死亡出口 + `on_death`）：

| 文件 | 改动 |
|---|---|
| `engine/death.py`（新） | `kill(state, unit, book, rng, templates)`：先跑 `on_death`，再处理遗体——**地块 → `despawn()`，战斗员 → `incapacitate()`**；幂等 |
| `engine/unit.py` | `Unit.on_death` / `UnitTemplate.on_death`（和标签钩子同一套 op），进存档 |
| `engine/checks.py` | 斩杀成功后不再直接 `incapacitate`，改调 `death.kill()` |
| `engine/effects.py` | 去掉 `summon` op 的重复日志（`summon.spawn` 自己会写） |
| `tests/test_death.py`（新，8 条） | 无 on_death 的行为不变、on_death 先于遗体处理、幂等、自删、地块走 despawn、清 turn_order、毁坏后召唤继任者、death_check 全链路 |

再按 §7.9 做掉第 2 步（范围伤害选择器）：

| 文件 | 改动 |
|---|---|
| `engine/effects.py` | 新 op **`area`**：`{radius, effects}`，对落点半径内**所有单位**（含自己/友军/地块）各跑一遍嵌套效果；子上下文沿用"施法者→落点"的衰减 |
| `engine/skill.py` | `_is_area()`：范围技能允许**打空地**（绕过"空地必须相邻"），否则落点够不着 |
| `engine/ai.py` | `take_turn(..., templates=)` —— 修了一个真 bug：AI 施法没传模板表，`on_death` 里召唤会让整局崩 |
| `data/skills/frost_burst.json`（新） | 「冰爆」3AP，落点 2 米内全体 16 冰霜 + 各掷一次毁坏判定 |
| `tools/check_content.py` | `OP_SCHEMA` 补 `area`，并**递归检查嵌套 effects**（不然里面写错 op 体检看不见） |
| `tests/test_area.py`（新，6 条） | 全打（含自己）、打到地块、圈外不打、范围技能可打空地、地块被打死触发 on_death、战斗员走同一条死亡路径 |

再做一批"地基收尾"（2026-12-08，用户指定 1+2+6）：

| 文件 | 改动 |
|---|---|
| `tools/check_content.py` | 补三处校验：**单位模板的 `auras` / `on_death` 效果链**（以前完全没查，写错 op 要到运行时才炸）、`summon.template` 引用、`area.radius` 必须是正数；`check_effect_list` 增加 `units` 参数并递归进 `area` |
| `engine/state.py` | `SAVE_VERSION` **1 → 2**；`load()` 读到**比自己新**的版本直接报错（不再读出一半）；`validate()` 加一条：`patch` 非空的单位必须是 `kind=="zone"` |
| `tests/test_save_load.py` | +3 条：写出的版本号正确、拒绝更新版本、老版本仍可读 |
| `tests/test_unit_state.py` | +2 条：战斗员带 `patch` 被拒、地块带 `patch` 正常 |

> 副作用（好事）：体检现在会扫 `auras` 里的 `tag_add`，所以"孤儿标签"从 17 降到 14——
> `burning` / `climbing` / `slowed` 终于被正确算作"有人用"了（之前工具不扫区域效果，误报）。

### AI 补刀 + 自保（2026-12-08）

| 文件 | 改动 |
|---|---|
| `engine/ai.py` | `_score` → `伤害 × 斩杀率`；新增 `KILL_CHANCE` / `DANGER_CHANCE` 两个占位阈值和 `self_care_skill()`；`take_turn` 改成四级优先链（收人头 → 自保 → 输出 → 靠近）；抽了 `_cast()` 统一"施法+日志+失败即停" |
| `tests/test_ai.py` | +5 条：优先补刀、危险时治疗、安全时不治疗、危险时上盾、已有护甲不重复上盾 |

### 推 / 拉（2026-12-08）

| 文件 | 改动 |
|---|---|
| `engine/unit.py` | 新数值 `displace_resist`（0–100，模板+实例+存档）：**缩放位移距离**，100 = 纹丝不动 |
| `engine/actions.py` | 新 `displace_to()`：被迫移动，**不扣行动力**、夹在棋盘包围盒内、被挡时按 0.1 米滑动避让、照常触发进入光环 |
| `engine/board.py` | `bounds()`：棋盘包围盒，用来防止把人推出场外 |
| `engine/effects.py` | 新 op `displace`（`mode: push/pull`、`distance`）；`EffectContext.origin_xy`（范围里是落点中心，单体是施法者） |
| `data/units/*_field.json` | 三个地块 `displace_resist: 100` |
| `tests/test_displace.py`（新，10 条） | 推离距离、抗性缩放、100% 不动、不扣 AP、被挡滑动、夹在棋盘内、范围牵引、保持 0.7 米、地块不动、推进光环上标签 |

### AI 会用范围 / 召唤（2026-12-08）

| 文件 | 改动 |
|---|---|
| `engine/ai.py` | `damage_profile()` **递归进 `area`** 找伤害；`_damaging_skills` 只留单体、新增 `_area_skills`；`pick_area()` 枚举敌方格当落点、**敌我收益相抵**、负收益不施放；`pick_summon()`（打不到人 或 人数劣势且不丢一刀）；`_cast()` 支持"落点"和"对自己"的日志措辞 |
| `tests/test_ai.py` | +9 条：`damage_profile` 两级、范围不算单体候选、两敌聚堆选范围、误伤友军不施放、`take_turn` 真用冰爆、无敌人可打时召唤、会少打一刀就不召唤、不占劣势不召唤 |

### 板块一：地块耐久数据（2026-12-08）

| 文件 | 改动 |
|---|---|
| `data/tags/fire_body.json`（新） | 「火焰之躯」：火 ×0（免疫）／冰 ×2.0／physical ×1.0 |
| `data/units/rubble_tile.json`（新） | 瓦砾地块：`kind: zone`、`resist: 30`、`displace_resist: 100`、光环给 `slowed` |
| `data/units/lava_field.json` | `resist: 40`、`tag_ids: ["fire_body"]`、`on_death` → 召唤瓦砾 |
| `data/units/mud_field.json` / `cliff_field.json` | `resist: 40`（有耐久但不会留下继任者） |
| `tests/test_terrain_durability.py`（新，6 条） | 火免疫、冰双倍、土中性、普通地块怕火、熔岩毁坏留瓦砾、抗性够高挨一下不碎 |

**现状说明**：`地块标签` 和 `区域单位` 仍然是**两套并行实现**（`demo` 用格标签、`field` 用区域单位），
要不要合并见 §7.8。

### 2026-12-06：连续坐标与区域（13 个提交）

按时间顺序：

| 提交 | 做了什么 | 为什么 |
|---|---|---|
| `52d8ff3` | 距离衰减：`reach`/`flat`/`power_scale` + 竞技场地图 + `dist` 命令 | 用"距离换伤害"取代"硬射程悬崖" |
| `2268b6f` | 三种曲线 `linear`/`soft`/`sharp` + 长枪 + 近战按强/弱剑身重设 | 不同武器要有不同"性格" |
| `40da9ad` | 射程双闸门（格数 + 米）、三段式兵种（剑盾/长枪/双手剑） | "选得中"和"打得疼"是两件事 |
| `339627d` | 引入 pygame（仅图形界面需要） | 连续空间没法用文本表达 |
| `c29f266` | **连续坐标 `unit.pos`** + `move_to` 自由移动 + `view.py` | 取消格子，是这一天的主线 |
| `b6ba4e7` | 截图进文档 | 视觉留证 |
| `664d21b` | 近战 `flat` 收回 0.40 | 格子适配的补丁要撤掉 |
| `8dd7cb8` | **区域单位**（`kind=zone`）+ `engine.preview` + `E-MODID` 校验 | 地块效果复用单位系统 |
| `84f550b` | 允许同格多人；`unit_at` 取最近 | 连续坐标下"一格一人"不成立 |
| `cb0dd2d` | 显式选移动/技能模式、出手顺序条、当前单位强高亮 | 用户反馈"不知道谁的回合、技能自动选" |
| `9ee8907` | 本文件诞生 | 交接 |
| `0c47f00` | `on_outgoing_skill` 钩子 + 移动按每米扣费 + 崖壁 | 完成"爬墙"：走不动 + 打不动 |
| `9ee8907` 之前 | `acf09a3` 删浏览器 UI、换文本界面 | 交互层换掉 |

---

## 3. 架构现状（改代码前必读）

| 概念 | 现在是什么 | **唯一出口**（别处不许自己算） |
|---|---|---|
| 位置 | 连续坐标 `unit.pos`，单位**米**，浮点 | `geometry.unit_xy(board, unit)` |
| 区域归属 | `unit.cell` 只是"算在哪块地"，**不是占位** | `state.unit_at()`（同格多人取最近） |
| 距离 | 直线距离（米） | `skill.distance_m(state, caster, cell)` |
| 伤害/斩杀预判 | 引擎统一算 | `engine.preview.skill_preview()` |
| 空间查询 | 谁在某点附近 | `engine.zones.units_within()` |
| 单位种类 | `kind = "combatant" \| "zone"` | 五处过滤：排序/胜负/占位/被攻击/挡路 |
| **AI 决策** | 每回合"能打就打伤害最高的，打不到就走近" | `engine/ai.take_turn()`；界面**不许**自己判断该打谁 |
| 敌我关系 | `side` 不同即敌对，`neutral` 不参与 | `ai.enemies_of()` / `ai.is_ai_controlled()` |
| **胜负** | 玩家视角：红方全灭=输，只剩红方=赢 | `factions.outcome(state)` → `"win"` / `"lose"` / `None` |
| 标签到期 | `on_expire`：**角色标签和地块标签都接上了**（按 1 次结算、不乘层数） | `hooks.run_expire()` / `hooks.run_cell_expire()`；角色走 `turn.end_turn`，地块走 `turn.end_round` |
| 存档 | 整局快照（棋盘也写进去，自包含） | `GameState.save()` / `GameState.load()`；界面只负责调它和报错 |
| 运行时增删单位 | 召唤 / 离场 | `summon.spawn()` / `summon.despawn()`；召唤物**插到召唤者后面**行动，地块召唤物不插队；`despawn` 会同时清 `turn_order` 并修正 `turn_index` |
| 被迫移动（推/拉） | `actions.displace_to()` | 不扣 AP、滑动避让、夹在棋盘内；`displace` op 负责算方向和抗性缩放 |

**单位换算**：`1 米 = 100 像素`（`geometry.PIXELS_PER_METER`）。地图坐标是像素，规则一律用米。

**移动**：`actions.move_to(state, uid, x, y, book=...)`
- 代价 = **距离 × 每米行动力**；每米行动力 = 1 + 标签的 `move_cost_add`
- 「攀爬中」→ 每米 3 点 → 5 行动力只能走 1.67 米
- 没有寻路、没有碰撞体；只有"目标点离别人不能少于 0.7 米"（`MIN_UNIT_GAP`）

**光环**（`unit.auras`，所有单位都能有；地块的"地块效果"就是它的光环）：
- 每条光环 = `radius` + `effects` + `label`。**光环只上标签，不造成伤害**
- **进入即上**：单位移动进入 → 立刻上标签（`auras.on_moved`，由 `move_to` / `move` / `summon.spawn` 调）
- **每回合续期**：光环拥有者自己的回合开始时续期一次（`turn.begin_turn` → `auras.refresh_auras`）
- **离开不摘**：标签靠自己的时限自然到期；同一标签**续期不叠层**（数据里写 `"refresh": true`）
- **伤害永远由标签结算**，且结算在"**标签持有者本人**的回合"（`tag.hooks.turn_start`）
- 光环**不作用于拥有者自己**
- **地块不是特殊机制**：`kind="zone"` 只表示物理语义（不占位、不能被当目标、不挡路）；地块也占行动槽，同 `patch` 共用一个

**修正链**（`effects.execute_effects`）：
```
先过出手方标签（on_outgoing_skill：攀爬 ×0.6、虚弱）
再过挨打方标签（on_incoming_skill：例 `construct` 对物理/火/冰 ×0.5、对心灵 ×0）
```

---

## 4. 设计决策记录

| 编号 | 决定 | 理由 |
|---|---|---|
| D1 | **取消格子，用连续坐标** | 用户要"现代 CRPG"的自由移动；格子装不下 2 米近战和 16 米弓的尺度差 |
| D2 | **距离衰减取代硬射程** | 硬射程是"悬崖"（差 1 厘米打不到），衰减是"斜坡"（每个位置都有代价和收益） |
| D3 | **近战也有衰减**（强剑身/弱剑身） | 用户提议：剑尖力矩小，力量传不进去。`flat` = 强剑身长度 |
| D4 | **枪没有距离短板** | 真实双手枪靠后手滑握调节距离；代价是不能持盾 → 抗性低（40 vs 剑盾 62） |
| D5 | **不用墙，用"降攻降速的区域"** | 用户提议：省掉寻路和碰撞；"爬墙确实能过，只是慢" |
| D6 | **地块 buff = 隐藏单位** | 复用回合钩子/标签/效果链，只引入一个新概念而不是两套系统 |
| D7 | **区域只施加标签** | "施加"和"持续"分开，避免双重结算 |
| D8 | **射程双闸门**：格数决定"选得中"，米决定"够得着" | 两者混在一起时语义会打架，测试也没法写 |
| D9 | **1 米 = 1 点行动力** | "走位"和"出手"抢同一个池子，距离成为一种资源 |
| D10 | **每个伤害技能都自带 `death_check`**（2026-12-08，用户拍板） | 核心机制是"没有血条、只有斩杀概率"，判定必须跟着每一次伤害走；之前只有三个技能能杀人是**漏写**，不是设计。治疗技能（包扎）不加 |
| D11 | **胜负 = 玩家视角**：红方全灭即输，只剩红方即赢（2026-12-08，用户拍板） | 三方图里"最后一个派系"会让玩家死光之后还要看 AI 打完；玩家关心的只有"我赢没赢"。`PLAYER_SIDE` / `NEUTRAL_SIDE` 在 `factions.py` 里是唯一来源，AI 归属也从这里取 |

---

## 5. 数值现状

### 武器曲线（威力 = 距离衰减后的比例）

| 距离 | 断魂一击（剑） | 长枪突刺 | 火焰箭（短弓） | 雷击 | 心魔碾压 |
|---|---|---|---|---|---|
| 1 m | 100% | 100% | 100% | 100% | 100% |
| 2 m | 11% | 100% | 100% | 100% | 100% |
| 3 m | 0% | 39% | 100% | 100% | 100% |
| 6 m | 0% | 0% | 97% | 77% | 67% |
| 10 m | 0% | 0% | 75% | 26% | 0% |
| 16 m | 0% | 0% | 0% | 0% | 0% |

| 武器 | 基伤 | reach | flat | curve |
|---|---|---|---|---|
| 断魂一击 / 烈焰斩 / 双手剑横扫 | 15 / 12 / 22 | 2.5 m | 0.40 | sharp |
| 长枪突刺 | 12 | 4.0 m | 0.60 | sharp |
| 火焰箭 | 20 | 16 m | 0.25 | soft |
| 雷击 | 15 | 12 m | 0.35 | linear |
| 心魔碾压 | 12 | 10 m | 0.40 | linear |

**曲线含义**：`flat` 之前的距离满伤；之后按 `linear / soft(先慢后快) / sharp(先快后慢)` 衰减到 `reach` 处归零。

### 兵种

| 兵种 | 抗性 | 技能 | 定位 |
|---|---|---|---|
| 剑盾兵 | **62** | 断魂一击 | 均衡、耐杀 |
| 长枪兵 | 40 | 长枪突刺 | 距离突出、防御弱 |
| 双手剑兵 | 40 | 双手剑横扫 | 伤害高、防御弱 |

> 抗性走指数曲线（`p = D/100 × 2^(−R/50)`），所以 62 vs 40 的差别是**斩杀率 8.5% vs 11.5%（相对差 35%）**，比直觉敏感。

### 区域

| 区域 | 半径 | 效果 |
|---|---|---|
| 泥沼（D5） | 4 m | 挂「减速」`slowed` |
| 熔岩地带（F6） | 3 m | 挂「灼烧」`burning`（每回合 3 点火焰） |
| 崖壁（G5） | 3.5 m | 挂「攀爬中」`climbing`（每米 3 AP，出手 ×0.6） |

### 2026-12-08 新增的两个技能（数值都是**占位**，可直接改 JSON）

| 技能 | AP | 目标 | 效果 | 定位 |
|---|---|---|---|---|
| 盾墙 `shield_wall` | 2 | 自己 | 挂 `armored`：抗性 **+15**，持续 **2 回合**，到期记「护甲碎裂」 | 换一回合硬度，用来熬过对面的爆发 |
| 治疗术 `heal_wounds` | 2 | 自己 / 相邻 1 个 | **减 8 点总伤害积累**（不分类型） | 比「包扎」（5 点、只减物理）强，代价是 2AP |

---

## 6. 已知问题

### 6.1 UI（用户 2026-12-06 反馈"不顺手"；2026-12-08 处理了一批）

> 用户原话："操作是能操作，但 UI 的操作上还是有点不顺手，不过先不处理先记录下来。"
> 2026-12-08 的结论：**6/4/5/1/2 已做；3（撤销）和 7（出手确认）明确不做。**

- [x] **鼠标点击 DPI 偏移**：`view.py` 现在按"窗口像素 / 逻辑画布"算 `dpi_scale`，
      鼠标事件先过 `logical_pos()`。合成点击验不出效果（dummy 驱动下比例恒为 1.0），
      **仍需真人鼠标确认一次**。
- [x] **`Tab` 只能查看**：被查看但非行动的单位现在画一圈**细灰环**（金圈 = 当前行动者），
      面板仍显示"（查看中，不能行动）"。行为没变，只是不再让人误会。
- [x] ~~没有撤销~~ → **不做**（用户原话"不打算悔棋"）。`play.py` 的 `z` 保留。
- [x] **移动前没有 AP 预览**：悬停时显示"X.XX 米 → Y AP"，不够行动力时数字变红。
- [x] **射程圈只画最大值**：现在画两圈——外圈 `reach`、内圈 `flat × reach`（满伤边界），
      并标注"满伤 ≤X.Xm"。
- [x] **站得近点中谁不确定**：`unit_at_screen()` 改成**取最近**（原来返回字典里第一个命中的，
      是真 bug）。
- [x] ~~点敌人直接出手~~ → **不做**（用户选择保持"点了就打"）。

### 6.2 内容

- **14 个孤儿标签**（`tools/check_content.py` 口径，2026-12-08 晚）：
  `beast bleeding blessed construct demon exposed hasted holy holy_sworn marked poisoned shadow shocked stunned`
  —— 没有任何技能/模板引用。工具现在会扫 `auras` 与 `on_death`，所以这个数字是准的
  （`burning` / `slowed` / `climbing` 等已被地块光环用掉）。
- 另外 `frost` 只剩冰爆在用，`holy` / `shadow` 登记了但没人用。
- `data/scenarios/demo.json` 是旧演示，与新数值不同步，可以删。

### 6.3 斩杀判定：**已于 2026-12-08 补齐**（见 §4 D10）

原来 9 个技能里只有断魂一击、心魔碾压、溃逃带 `death_check`，其余 5 个只加伤害、
不掷判定 —— 表现是"斩杀率 100% 却永远打不死人"。现在 `flame_bolt` / `spear_thrust` /
`great_slash` / `lightning_bolt` / `fire_slash` 都补上了同一条
`{"op": "death_check", "rule": "execution"}`，验证见 git `data/skills/*.json` 的提交。
`self_mend`（包扎）**故意没加**：它是治疗，不该掷失能判定。

---

## 7. 下一步

### 7.1 人机单位 v1 —— **已完成（`3324479`）**

形态就是当初设计的"最笨但能打"：

```
每个 AI 单位的回合：
  能打 → 选「伤害最高」的 技能 × 目标（同分看斩杀率），最多打 2 次
  打不到 → 朝最近敌人走到「满伤边界」（reach × flat），再打
  走不动 / 打不着 → 把原因写进日志，结束回合
```

**刻意没做的**（别以为是漏了，做之前先看 §6.3 和这里）：

| 没做 | 为什么 |
|---|---|
| 自身暴露风险（§7.1 原公式的后半项） | `skill_preview` 只能用施法者**当前**坐标，算不出"站到 P 点会挨多少" |
| 行动力循环 | 一回合最多 2 个动作，多给会把"行动力不够还出手"这类 bug 藏起来 |
| 打多个目标 / 优先残血 | 第一版只按"打得疼"打分，不按"打得死"挑目标 |
| AI 用自疗、逃跑、区域 | 只用了带 `reach` 的伤害技能 |

### 7.2 斩杀判定缺口 —— **已完成（2026-12-08，D10）**

5 个技能补了 `death_check`，`self_mend` 故意没加。现在一次 12 点伤害在抗性 0 的目标上
就是 12% 失能概率，AI 和玩家都能真的把人打下去。

### 7.3 AI v2 —— **部分完成（2026-12-08）**

已做：

- **`_score` 改成 伤害 × 斩杀率**（原来只看伤害，所以 AI 会对着 5% 斩杀率的目标磨，
  放着旁边 60% 的残血不管）。实测量化：残血目标 19.4 伤害 / 59.7% → 11.61 分，
  满血目标 20.0 伤害 / 10% → 2.00 分，旧规则选前者、新规则选后者。
- **自保优先链**：① 斩杀率 ≥ `KILL_CHANCE`(0.8) → 先收人头 ② 自己的失能概率 ≥
  `DANGER_CHANCE`(0.25) → 用"保命技能"（效果里有 `damage_remove` 的治疗，或给自己上
  还没挂着的 `tag_add` 增益）③ 否则照常打 ④ 打不到就走近。
  这两个阈值是**占位值**，调起来只改 `engine/ai.py` 顶部两个常量。
- **会用范围技能**：`damage_profile()` 递归进 `area` 找伤害；`pick_area()` 枚举
  "敌方所在格"当圆心，收益 = Σ(对敌 伤害×斩杀率) − Σ(对自己人 同样口径)，
  **负收益不施放**（不会往自己人堆里放冰爆）。
- **会召唤**：`pick_summon()` 在两种情况下用——① 本来就打不到人；② 人数劣势且
  召唤完**还剩得下一次进攻**。不做"召唤物值多少分"的估值（那是玩法判断）。

还没做：

- 会退、会站位（要先给 `preview` 加"假设位置"参数）
- 同一格多敌人时按"最近的"选，而不是按格打
- 范围收益**不含标签修正**（亡灵怕火这类），只看基伤 × 距离衰减

### 7.4 UI —— **已处理（2026-12-08）**

§6.1 七条里：点选取最近 / 悬停 AP 预览 / 射程双圈 / DPI 换算 / Tab 查看区分**已做**；
撤销、出手确认按用户要求**不做**。剩下没有排期的只是"手感细节"，等真机反馈。

### 7.5 内容

- 给 **14 个孤儿标签**配"施加器"技能（每轮做 3 个，能验证就算完成）
- 删除 `demo.json`（和 `demo1.json` 重复）

### 7.6 缺的部件 + 工作安排（**2026-12-08 已全部完成**）

> 原话："这是工作安排，不是让你立刻动手。" 状态：`做` = 已批准待排期，`构思` = 先出方案再动手，
> `不管` = 明确不做。

| # | 部件 | 状态 | 说明 / 动手前要回答的问题 |
|---|---|---|---|
| 1 | 存档 / 读档接进界面 | ✅ **已完成（2026-12-08）** | 文本界面 `save [名字]` / `load [名字]`（默认 `quick`）；图形界面 **F5 存 / F9 读**（单槽位）。`GameState.save/load` 原本就有，这次是接线 + 10 条测试 |
| 2 | `on_expire` 钩子 | ✅ **已完成（2026-12-08）** | 标签到期时跑 `on_expire`（按 1 次结算、不乘层数）；"被 `tag_remove` 移除"不算到期。载体：`armored` 到期打「护甲碎裂」日志 |
| 3 | 回合跳过（定身） | ✅ **已定，不做**（OQ-21） | 只用 `ap_add` 把行动力扣到 0：被定身者回合开始的灼烧照常结算。**"整回合跳过"明确不做** |
| 4 | "减总伤" op | ✅ **已完成（2026-12-08）** | 新 op `damage_remove`：不写 `type` 就从积累最多的类型开始扣；载体：「治疗术」减 8 点总伤 |
| 5 | 范围效果（AoE） | **构思** | ⚠️ **没有格子了**，"目标格+相邻格"的说法作废（GAP-05）。要重新定义"落点 + 半径 R 米内的单位"，实现上可复用 `zones.units_within`，缺的是**单位选择器**和"落点"这个输入 |
| 6 | `knockback`（推击） | ✅ **已完成（2026-12-08）** | 统一成 op `displace`：`mode=push/pull` + `distance`；单体与范围共用（范围里放 displace 就是"全体牵引"）；`displace_resist`（0–100）缩放距离，100 = 纹丝不动（地块） |
| 7 | `summon`（召唤） | ✅ **已完成（2026-12-08）** | `engine/summon.py` 的 `spawn/despawn` + op `summon`/`despawn`；召唤物**本轮不插队**，下一轮 `begin_round` 才排进去。载体技能「亡者复生」`raise_dead`（还没挂到任何单位上） |
| 8 | 图形界面 7 条 | **先不管** | 清单见 §6.1 |

**建议顺序**（仅供参考，顺序由你定）：~~1~~（已完成）→ 2 → 4（小、不碰规则结构、各自带单测）
→ 3 已定（OQ-21，不做机制）→ 5 / 6 / 7 等构思定案 → 8 最后。

### 7.7 还没想清楚的结构性缺口

`data/scenarios/*.json` 的 schema 只有 `id / name / map / factions / units`，**表达不出任何目标**：
没有胜利条件类型、没有回合上限、没有"守住某点"。现在唯一的玩法是清场。
要不要做、做哪种，都是玩法决定，先记在这里。

### 7.8 地块标签 vs 区域单位（**2026-12-08 已完成，只剩 gen_map 与存档版本**）

同一件事现在有两套实现：

| | 地块标签 `state.cell_tags` | 区域单位 `kind="zone"` |
|---|---|---|
| 挂在哪 | 具体的**格** | 棋盘上一个**点 + 半径** |
| 结算 | 站上去的角色 `turn_start`；`end_round` 统一倒计时 | 每轮开场按先攻跑，对半径内的人挂标签 |
| 谁在用 | `voronoi_map`（`demo` / `demo1`）：16 个格 | `field`：泥沼/熔岩/崖壁 |

合并方向只能是"地块标签 → 单位"（反过来等于把半径和每轮结算塞回标签）。
但**前置条件是能运行时生成/销毁单位**（§7.6 第 7 项 `summon`），否则"一块地着火"没法表达。
2026-12-08 决定：先补对称（已完成），合并等 `summon`。

**然后summon 做完、并且区域改成"占行动顺序 + 同 patch 共用一个槽"**（见 §2）：
合并的技术前置已经齐了，但**还没做**——它要动 `state.cell_tags`、`cell_tag_add/remove`、
`cell_has` 条件、地图 schema、存档格式和一批反应链测试，单独一轮做。

**2026-12-08 又进一步**：光环已经抬成"所有单位的能力"（`Unit.auras`），并且语义定为
"进入即上标签 / 拥有者回合续期 / 离开不摘 / 不叠层 / 只上标签不造成伤害"。
所以合并的目标形态明确了——**每个格标签 = 一个带光环的地块单位**：

**2026-12-08 定案（用户重构思后）**：13 个格子标签**全部删掉**，同类合并，地块身份改由**模板**承担。
原来 13 个里实际只有 5 种机械效果（火 4／火 5／火 8+减速／减速×4／减速+寒冷／减速+潮湿），
所以合成 **6 个模板**：

| 模板 | 光环（半径 **0.5 米**＝直径 1 米） | 抗性 | `on_death` |
|---|---|---|---|
| `rough_tile` 难行地面 | `slowed` | 40 | — |
| `snow_tile` 积雪 | `slowed` + `chilled` | 40 | → `rough_tile` |
| `water_tile` 激流 | `slowed` + `wet` | 40 | — |
| `fire_tile` 着火地面 | `burning`（**每轮叠一层**，不写 refresh） | 40 | → `rough_tile` |
| `flammable_tile` 易燃物 | 无 | 10 | → `fire_tile` |
| `fragile_tile` 易碎结构 | 无 | 10 | → `rough_tile` |

- 同类合并：泥泞/崎岖/流沙/瓦砾 → `rough_tile`；燃烧地表/火海/熔岩 → `fire_tile`（强度靠 burning 层数）
- 视觉差异以后由 UI 用图片区分（同一模板可覆盖 `unit.image`）
- 地图改用 `cell.tiles: ["rough_tile"]`，载入时生成地块单位；**相互重叠的格算同一片**（同 patch）
- 状态标签不新增：`slowed` / `chilled` / `wet` / `burning` / `climbing` 都已存在

### 板块二进度（2026-12-08）

已完成：

| # | 事项 |
|---|---|
| 1 | 6 个地块模板（见上表） |
| 2 | `Cell.tiles` 字段 + `scenario._spawn_map_tiles()`（生成地块、半径取模板、**重叠合并成 patch**） |
| 3 | `voronoi_map` 迁移：14 个格子 → `tiles`（water 7 / rough 3 / flammable 3 / snow 1），`cell.tags` 删除 |
| 4 | `check_content` 校验 `cell.tiles`（模板存在且 `kind=="zone"`） |
| 5 | `tests/test_terrain_tiles.py`（7 条：生成、半径、多地块同格、重叠合并、不相邻分开、传递合并、整片一个行动槽） |

**2026-12-08 第二轮（用户逐条拍板：删 1、删 2、3 等会、4 等大版本、5 做顺序条）**：

| # | 事项 | 状态 |
|---|---|---|
| 1 | 删 13 个格子标签 | ✅ 已删（`data/tags/` 从 49 → **36**） |
| 2 | 删 `state.cell_tags` / `tick_cell_tags` / `hooks.run_cell_hooks` / `run_cell_expire` / `end_round` 的地块倒计时 / 两个 `cell_tag_*` op | ✅ 已删；`cell_has` 条件改成**显式报错**（写它的数据不会被静默忽略） |
| 3 | 反应链 9 条改写成 `on_death` | ⏸ **等会**（用户明确押后） |
| 4 | 存档版本 → 3 | ⏸ 等最终大版本一起重做 |
| 5 | 顺序条里的地形画成窄色块、不写全名 | ✅ `view.draw_turn_strip()` + `terrain_color()`（按模板 id 认色） |

顺带处理：`data/terrains.json` 里的 tag 列表**全部清空**（地形类型只剩展示用，地块改由 `cell.tiles` 表达）。
⚠️ `tools/gen_map.py` 仍然按 terrains 的 tags 写 `cell.tags`，生成出来的图要用时得改成写 `tiles`。

**反应链 9 条的去向（2026-12-08 逐条过完）**：

| # | 原链 | 现在 |
|---|---|---|
| 1 | 燃烧地表 + 火 → 火海 | 不需要了：`fire_tile` 的 burning 每轮叠层 |
| 2 | 燃烧地表 + 冰 → 消失 | ✅ `fire_tile` 被打坏就消失（不留继任者） |
| 3 | 易燃物 + 火 → 燃烧地表 | ✅ `flammable_tile` `when fire` → `fire_tile` |
| 4 | 油污 + 火 → 火海 | ✅ 并入 `flammable_tile`（同一结果） |
| 5 | 易爆物 + 火 → 火海 + 炸邻格 | ⛔ **永不实现**（用户定：炸邻格不做），并入 `flammable_tile` |
| 6 | 易碎结构 + 物理 → 瓦砾 | ✅ `fragile_tile` `when physical` → `rough_tile` |
| 7 | 积雪 + 火 → 泥泞 | ✅ `snow_tile` `when fire` → `rough_tile` |
| 8 | 寒冷 + 火 → 解除 | ✅ 还在（单位标签 `chilled` 的 reactions） |
| 9 | 潮湿 + 火 → 解除 | ✅ 还在（单位标签 `wet` 的 reactions） |

**为此新加的两样机制**：

- `Unit.last_damage_type`：记住**最后一次实际掉血**的类型（0 伤害不算），进存档
- `on_death` 的每条效果可以带 `when: {damage_type: ...}`，按上面那个类型判断
  → 于是"积雪被火烧化→难行地面""被砍碎→消失"能分开写

**还没做（下一步）**：

| # | 事项 | 影响 |
|---|---|---|
| 1 | `tools/gen_map.py` 写 `tiles` 而不是 `tags` | 工具（新发现） |
| 2 | 存档版本 → 3 | 等最终大版本 |


后果：地形伤害从"角色回合开始"移到"地块自己的回合"（这是"地块是单位"的必然结果）。
反应链的 `cell_tag_add/remove` 换成 `summon/despawn`；`cell_has` 条件改成"该格有没有带这个标签的地块单位"；
然后删 `state.cell_tags` / `tick_cell_tags` / `hooks.run_cell_*` / 两个 `cell_tag_*` op。

---

### 6.4 红方全灭后对局不结束 —— **已解决（2026-12-08，D11）**

原来 `outcome()` 只在"只剩一个参战派系"时返回胜者，`field` 是三方，所以红方被打光之后
还会继续播蓝绿 AI 互殴。现在改成玩家视角：**红方全灭 = 输，只剩红方 = 赢**，
`play.py` 立刻打印「你输了 —— 红方全灭」，`view.py` 在棋盘中央挂横幅并停止接受操作。

---

### 7.9 地块 = 会被打坏的耐久单位（**2026-12-08 已完成**）

**目标**：把"反应链"换成"护甲/免疫 + 伤害积累 + 斩杀（毁坏）"，地块和士兵共用同一套死亡规则。

已确认的三个决定：

| # | 决定 | 值 |
|---|---|---|
| 1 | **"点燃" = 把油污打坏**（不再有"一碰就变"的反应） | 火把油污打坏 → `on_death` 里 summon 燃烧地表 |
| 2 | **克制表**（火地块） | 火 ×0（免疫）／冰 ×2.0／土=physical ×1.0 |
| 3 | **地块耐久** | `resist: 40`（占位，后面统一调） |

复用（不用新造）：

| 能力 | 现成实现 |
|---|---|
| 克制/抵抗/**免疫** | 标签 + `on_incoming_skill` + `param_mul` + `when.damage_type`；`construct` 已有 `mind ×0` 的真免疫先例 |
| 耐久与毁坏判定 | `Unit.resist` + `checks.death_probability`（`p = D/100 × 2^(−R/50)`） |
| 生成/销毁 | `summon.spawn` / `despawn` |
| 光环 | `Unit.auras`（进入即上标签、拥有者回合续期） |

要新加的四样：

1. **`on_death` 效果链** + 统一死亡出口 `kill()`（✅ **已完成 2026-12-08**，见 §2）
2. **范围伤害选择器**（✅ **已完成 2026-12-08**）：新 op `area`，落点=目标格中心、半径按米、**全打**（含自己/友军/地块）
3. **地块数据**（✅ **已完成 2026-12-08**）：`fire_body`（火 ×0／冰 ×2.0／土 ×1.0）、三个地块模板 `resist: 40`、
   熔岩 `on_death` → 召唤 `rubble_tile`（瓦砾，`resist: 30`，光环给 `slowed`）
4. **反应链迁移**：油污→燃烧地表 改成死亡链，然后删 `cell_tag_add/remove`（属于板块二，未做）

实测（真实 `field` 场景，r1 拿冰爆打熔岩）：

```
熔岩：抗性 40.0 | 标签 ['fire_body'] | 位置 F6
第 1 发冰爆：冰霜积累 20.7        ← 16 × 衰减 0.646 × 2.0（冰克制）
第 2 发冰爆：熔岩毁坏，原地留下 rubble_tile
```

#### `on_death` 的形态

和标签钩子同一套结构（就是一串 op），**不发明新语言**：

```jsonc
"on_death": [
  { "op": "summon", "template": "rubble_tile", "at": "caster_cell" }
]
```

死亡出口统一成：

```
death_check 成功 → death.kill(state, unit)
                    ├─ 跑 on_death 效果链（可 summon / 上标签 / 打伤害）
                    └─ 处理遗体：地块 → despawn()；战斗员 → incapacitate()
```

> **已修正（2026-12-08）**：§3 原来写"亡灵怕火 ×0.5"，但 `undead.json` 的 hooks 是空的——
> 数据里真正有克制/免疫的是 `construct`（物理/火/冰 ×0.5、心灵 ×0）等 13 条。已按数据改写 §3。

#### 待做（2026-12-08 记下，还没做）：按伤害类型分口径的斩杀

**现状**：机制**已经有一半**——`checks.CheckRule.damage_types` 是**元组**，`None` = 全部类型之和，
也可以写成 `("frost", "physical")` 只算那几类；`_make_handler` 就是 `unit.total_damage(rule.damage_types)`。

已注册的三条规则：`execution`（全部）／`mind_shatter`（只看心灵）／`rout`（只看溃逃）。

**缺的是**：规则只能在 `engine/checks.py` 里用 `add_rule(...)` 注册（一路 Python 代码），
数据里没法自己写"只算冰和土"。所以"火地块被火触发斩杀"这种漏洞现在补不了。

**两条做法**（选一条实施）：

| 做法 | 内容 | 代价 |
|---|---|---|
| A. 加规则 | `checks.py` 里加一行 `add_rule(CheckRule(id="cold", damage_types=("frost","physical")))`，技能写 `"rule": "cold"` | 便宜；但每要一个组合就得改代码 |
| B. 数据内联 | `death_check` 允许 `{"op":"death_check","types":["frost","physical"]}`，没写 `types` 就走 `rule` | 数据驱动、组合自由；要改 op + 校验 + 单测 |

倾向 B（和项目"数据与代码分离"的原则一致），但要单独一轮做。

### 7.10 下次从哪开始（2026-12-08 收尾时记）

**先做这两件收尾**（都是"现在不做就会埋雷"）：

| # | 事情 | 为什么 |
|---|---|---|
| 1 | `tools/gen_map.py` 改成写 `cell.tiles` | 它现在仍按 `terrains.json` 的 `tags` 写 `cell.tags`（字段和那批标签都已删除），跑一次就会生成一堆指向不存在标签的图，`check_content` 直接报错 |
| 2 | `SAVE_VERSION` 2 → 3 | 存档结构已经变过两次（`cell_tags` 消失、`last_damage_type` 新增），版本号还停在 2，旧档兼容靠 `from_dict` 兜着，但没法判断"这是哪一版" |

**等你定大版本方向后再动**：

- 内容扩展：技能 13 → 24、14 个孤儿标签配"施加器"技能（`docs/06-content-plan.md` 有分批表）
- 数值调参：地块 `resist: 40`、位移抗性、AI 的 `KILL_CHANCE` / `DANGER_CHANCE` 全是占位值
- `field` 用 3 个半径 3–4 米的大地块，`demo` 用 14 个半径 0.5 米的小地块——两种规模并存，
  以后统一时要把 `field` 改成"小地块拼形状"

**可选的引擎项**（不急）：

- AI 还不会用**推/拉**和"光环"类技能；`pick_summon` 也不评估召唤物价值
- `view.py` 的 DPI 换算需要**真人鼠标**确认一次（无头驱动下比例恒为 1.0，验不出来）
- `data/scenarios/demo.json` 与 `demo1.json` 重复，可删

---

## 8. 踩过的坑（别再踩）

**① 格子假设会逐个爆炸。** 从"格"改到"连续坐标"后，凡是隐含格子的规则都会依次出事，今天爆了三次：

| # | 假设 | 现象 | 修法 |
|---|---|---|---|
| 1 | 射程 = 走几格 | 8 米外打不到 | `_check` 加"米"闸门 |
| 2 | 相邻 = 满伤 | 2 米格子上近战永远打不满 | `flat` 收窄 + 位置连续 |
| 3 | 一格一人 | 点一下移动就 `StateError` 崩溃 | `validate` 去掉该约束 |

**加任何新功能前先自问："这条规则假设了格子吗？"**

**② `stat_modifier` 不写 `id` 会静默出错。** 默认 id 是 `"技能名:属性"`，无技能时退化成 `"effect:属性"`，
两个来源互相覆盖、到期一起消失。已有 `E-MODID` 校验兜住。

**③ Python 往 GBK 控制台打印 `▶` 会直接崩。** 已全换成 GBK 可编码字符（`●` / `>`）。

**④ pygame 窗口被 DPI 放大后，窗口尺寸 ≠ 逻辑画布。** 换算点击坐标要乘缩放比。

**⑤ 后台启动 GUI 必须用 job，不能用 `Start-Process`。** 命令一结束子进程就被回收，窗口会瞬间消失。

**⑥ "AI 打不死人"先查数据，别改 AI。** 2026-12-08 实测 AI 打了 7 轮、伤害 600 也不死，
第一反应容易是"AI 选招错了"，实际是 §6.3：那 5 个技能根本没有 `death_check`。
排查顺序：`data/skills/*.json` 的 effects → 再看 `preview.chance` → 最后才怀疑选招函数。

**⑦ 连续坐标上的走位，别用"比例"随手除。** 我从"剩余距离/总距离"当作推进比例，
结果把单位送到了敌人 0.63 米处（撞 `MIN_UNIT_GAP` 0.7 被拒），表现为 AI 原地不动。
正确做法：先算**要走多少米**，比例 = 走的米数 / 当前间距。单测 `test_02_moves_closer` 就是这么抓到的。

**⑧ 补了 `death_check` 之后，测试里"连续打同一个目标"会随机失败。** 2026-12-08 实测：
`test_actions.TestCellReactions` 连放两次火焰箭，第一次把目标打死了，第二次就报"目标类型不符"，
大约 1/8 的概率挂。这类测试测的是别的东西（地块反应），把目标抗性拉满（`Stat(1000)`）就稳定了。（注：这组测试在删掉格标签时已经整组删除。）

**⑨ 批量删代码时不要按"行号区间"切，按函数边界切。** 2026-12-08 删 `cell_tag_*` op 时，
我用"从 `_cell_tag_stacks` 到 `cell_tag_add`"整段截断，结果把夹在中间的 `damage_add` /
`damage_remove` / `tag_add` 等一堆 op 全删了——91 个测试报"未知 op"。**先 `git checkout` 回滚，
再用"从某个 def 到下一个 def"的边界删，删完核对 `OP_REGISTRY` 的键集合**。
**以后写"多回合/多次施法"的测试，先问一句：这个目标会不会中途死掉？**

**⑨ `end_round()` 一直没被界面调用。** 2026-12-08 发现的：地块标签的倒计时写在 `end_round` 里，
但 `play.py` / `view.py` 开新一轮时都是直接 `begin_round`，于是 `demo` 地图上的火/泥在真实对局里
**永远不会到期**（只有测试里跑到过）。已接上。教训：**"引擎里有"不等于"游戏里会发生"**——
加完一个机制，要在界面里真的看一眼，别只看单测绿。

**⑩ `History.undo()` 是"返回旧状态"，不是"原地回滚"。** 2026-12-08 发现 `play.py` 的失败分支写成
`self.history.undo(self.state)` 却**没赋回** `self.state`——等于什么都没回滚，还白白弹掉一个撤销点。
正确写法：规则拒绝用 `history.drop_last()`（状态没变，丢掉多余快照）；执行到一半抛异常用
`self.state = history.undo(self.state)`。

---

## 9. 文档地图

| 文件 | 内容 |
|---|---|
| `HANDOFF.md` | 本文件：交接、现状、决策、下一步 |
| `README.md` | 玩法与命令说明 |
| `docs/00-index.md` ~ `06-content-plan.md` | 早期的设计与内容规划（**部分数字已过期**，以本文件为准） |
| `docs/screenshots/` | 界面截图 |
| `E:\Games\AGENTS.md` | 跨项目协作协议（AI 每次会话先读） |
| `E:\Games\README.md` | 模板使用说明 |

> `docs/` 里六份文档是"格子时代"写的，`02-tasks.md` 的进度数字（117 条测试等）已经不准。
> 冲突时**以 `HANDOFF.md` 和 `git log` 为准**。
