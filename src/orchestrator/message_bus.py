"""单进程 pub/sub 消息总线，记录所有 Agent 间消息到 agent_trace.jsonl。"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Message:
    """Agent 间传递的消息。"""

    topic: str
    sender: str
    payload: dict[str, Any]
    timestamp: float = field(default_factory=time.time)
    msg_id: str = ""

    def __post_init__(self) -> None:
        if not self.msg_id:
            self.msg_id = f"{self.sender}-{self.topic}-{int(self.timestamp * 1000)}"


Handler = Callable[[Message], None]


class MessageBus:
    """轻量事件总线，支持 pub/sub 与持久化 trace。"""

    def __init__(self, trace_path: Path | None = None) -> None:
        self._subscribers: dict[str, list[Handler]] = defaultdict(list)
        self._history: list[Message] = []
        self._trace_path = trace_path

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._subscribers[topic].append(handler)

    def attach_observer(self, handler: Handler) -> None:
        self.subscribe("*", handler)

    def publish(self, msg: Message) -> None:
        self._history.append(msg)
        self._persist(msg)
        for handler in self._subscribers.get(msg.topic, []):
            handler(msg)
        for handler in self._subscribers.get("*", []):
            handler(msg)

    def send(self, topic: str, sender: str, payload: dict[str, Any]) -> Message:
        msg = Message(topic=topic, sender=sender, payload=payload)
        self.publish(msg)
        return msg

    @property
    def history(self) -> list[Message]:
        return list(self._history)

    def history_for_topic(self, topic: str) -> list[Message]:
        return [m for m in self._history if m.topic == topic]

    def _persist(self, msg: Message) -> None:
        if self._trace_path is None:
            return
        self._trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self._trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(msg), ensure_ascii=False) + "\n")
