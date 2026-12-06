"""撤消/重做：用整份快照，不做反向操作。

为什么用快照而不是"反向执行"
--------------------------
反向执行看起来省内存：加了多少伤害就减回去、挂了什么标签就摘掉、扣了几点行动力就加回来。
但每个 op 都必须写出精确的逆操作，而且**随机数不可逆**——
死亡判定已经掷出的骰子，没法"反掷"回去。

快照笨一点：每次动手前把整个 `GameState` 序列化存一份。
但它是**天然正确**的——撤销就是把旧快照读回来，不需要理解任何规则。
一局的存档在这个项目里只有几 KB，存 50 份也无所谓。

代价是：撤销之后重做栈必须清空（因为分叉了）。这是标准做法，不是缺陷。
"""

from __future__ import annotations

from .state import GameState

__all__ = ["History"]


class History:
    """快照栈。`record()` 在改动**之前**调用。"""

    __slots__ = ("limit", "_undo", "_redo")

    def __init__(self, limit: int = 50) -> None:
        if limit < 1:
            raise ValueError("撤销步数上限至少为 1")
        self.limit = limit
        self._undo: list[dict] = []
        self._redo: list[dict] = []

    # ---- 记录 ----

    def record(self, state: GameState) -> dict:
        """在即将改动 state 之前调用，返回刚存下的那份快照。

        返回快照是为了让调用方能在操作后比对：如果状态根本没变，
        就用 `drop_last()` 把这份多余的撤销点丢掉——否则用户按撤销会"什么都没发生"。
        """
        snapshot = state.to_dict()
        self._undo.append(snapshot)
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        # 新的操作让"未来的分支"作废，重做栈必须清空
        self._redo.clear()
        return snapshot

    def drop_last(self) -> None:
        """撤回刚记录的那一份。

        用于"先记录、再执行"的模式：动作被规则拒绝时（比如行动力不够），
        状态没变，那份快照就是多余的——留着会让用户按撤销却"什么都没发生"。
        """
        if self._undo:
            self._undo.pop()

    # ---- 回退 / 重做 ----

    def undo(self, current: GameState) -> GameState | None:
        """回到上一步。没有可撤销的返回 None。"""
        if not self._undo:
            return None
        self._redo.append(current.to_dict())
        return GameState.from_dict(self._undo.pop())

    def redo(self, current: GameState) -> GameState | None:
        """重做刚才撤销掉的那一步。没有可重做的返回 None。"""
        if not self._redo:
            return None
        self._undo.append(current.to_dict())
        return GameState.from_dict(self._redo.pop())

    # ---- 查询 ----

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def depth(self) -> int:
        return len(self._undo)

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()
