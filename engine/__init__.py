"""规则引擎。不依赖任何第三方包，也不依赖 Web 层。

模块
----
board.py    棋盘：不定形图、邻接、BFS 距离
unit.py     角色：Stat / TagRef / UnitTemplate / Unit
state.py    整局状态：棋盘 + 角色 + 地块标签 + 日志，可整体序列化
journal.py  动作日志：每一步的前值 → 后值
tags.py     标签定义：从 data/tags/ 读，钩子时机与效果
hooks.py    钩子编排：把"谁的回合开始"翻译成"跑哪些标签"
modifiers.py 参数修正：目标标签改写技能数值
checks.py   失能判定：失能概率、掷骰、离场
factions.py 派系与胜负：最后一个还有活人的参战派系获胜
scenario.py 场景：地图 + 派系 + 摆位 → 初始状态
turn.py     回合：行动顺序、回合推进、行动力刷新
skill.py    技能：数据、加载、目标合法性校验
effects.py  效果：op 注册表与执行
actions.py  动作：移动、施法

这里刻意**不在 `__init__` 里做导入**：各模块互相引用关系保持显式，
避免循环导入，也避免"改一个模块导致整包炸掉"。
"""

__all__ = [
    "board",
    "unit",
    "state",
    "journal",
    "tags",
    "hooks",
    "modifiers",
    "turn",
    "skill",
    "effects",
    "actions",
    "checks",
    "factions",
    "scenario",
]
