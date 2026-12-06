"""动作日志：把每一步的数值变化都记下来。

DEC-12 定的是"中间值都记"——不只记"谁对谁用了什么技能"，而是每个 op 都留
**前值 → 后值**。代价是存档变大，收益是：
- 出 bug 时不用猜是哪一步算错的；
- 前端可以直接把日志铺成战斗记录；
- 判定过程（失能概率、掷骰）有地方安放。

一条日志分两个层次：
- `kind="action"`：一次动作的头，比如"骷髅兵甲 使用 断魂一击 → b 格"
- `kind="effect"`：动作内部的每一步，比如"物理伤害 24 → 39"
- `kind="check"`：概率判定，记失能概率与掷骰
- `kind="turn"` / `"system"`：回合推进、系统提示、跳过的操作
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

__all__ = [
    "KIND_ACTION",
    "KIND_EFFECT",
    "KIND_CHECK",
    "KIND_TURN",
    "KIND_SYSTEM",
    "LogEntry",
    "Journal",
]

KIND_ACTION = "action"
KIND_EFFECT = "effect"
KIND_CHECK = "check"
KIND_TURN = "turn"
KIND_SYSTEM = "system"


@dataclass(slots=True)
class LogEntry:
    round_no: int
    kind: str
    actor: str = ""
    action: str = ""
    target: str = ""
    op: str = ""
    before: Any = None
    after: Any = None
    note: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "round_no": self.round_no,
            "kind": self.kind,
            "actor": self.actor,
            "action": self.action,
            "target": self.target,
            "op": self.op,
            "before": self.before,
            "after": self.after,
            "note": self.note,
            "detail": dict(self.detail),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LogEntry:
        return cls(
            round_no=int(data.get("round_no", 0)),
            kind=data.get("kind", KIND_SYSTEM),
            actor=data.get("actor", ""),
            action=data.get("action", ""),
            target=data.get("target", ""),
            op=data.get("op", ""),
            before=data.get("before"),
            after=data.get("after"),
            note=data.get("note", ""),
            detail=dict(data.get("detail", {})),
        )

    def __str__(self) -> str:
        parts = [f"[轮{self.round_no}]"]
        if self.actor:
            parts.append(self.actor)
        if self.action:
            parts.append(self.action)
        if self.target:
            parts.append(f"→{self.target}")
        if self.op:
            parts.append(self.op)
        if self.before is not None or self.after is not None:
            parts.append(f"{self.before} → {self.after}")
        if self.note:
            parts.append(f"({self.note})")
        return " ".join(parts)


class Journal:
    """日志容器。挂在 GameState 上，随存档一起走。"""

    __slots__ = ("entries",)

    def __init__(self, entries: list[LogEntry] | None = None) -> None:
        self.entries: list[LogEntry] = list(entries or [])

    def add(
        self,
        *,
        round_no: int,
        kind: str,
        actor: str = "",
        action: str = "",
        target: str = "",
        op: str = "",
        before: Any = None,
        after: Any = None,
        note: str = "",
        **detail: Any,
    ) -> LogEntry:
        entry = LogEntry(
            round_no=round_no,
            kind=kind,
            actor=actor,
            action=action,
            target=target,
            op=op,
            before=before,
            after=after,
            note=note,
            detail=dict(detail),
        )
        self.entries.append(entry)
        return entry

    # ---- 容器行为 ----

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self) -> Iterator[LogEntry]:
        return iter(self.entries)

    def __getitem__(self, index: int) -> LogEntry:
        return self.entries[index]

    def clear(self) -> None:
        self.entries.clear()

    # ---- 序列化 ----

    def to_list(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self.entries]

    @classmethod
    def from_list(cls, data: list[dict[str, Any]] | None) -> Journal:
        return cls([LogEntry.from_dict(d) for d in (data or [])])

    def text_lines(self) -> list[str]:
        """调试/导出用：一行一条。"""
        return [str(e) for e in self.entries]
