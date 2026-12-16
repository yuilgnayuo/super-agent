import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional


class SSEStreamer:
    """Emit a consistent, ordered SSE envelope for one session."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.message_counter = 0
        self.events = []
        self.queue: asyncio.Queue[str] = asyncio.Queue()

    async def emit(
        self,
        method: str,
        content: str = "",
        data: Optional[Dict[str, Any]] = None,
        tool_id: Optional[str] = None,
        is_final: bool = False,
    ) -> str:
        if method not in {"tool_call", "message_chunk", "thought_chunk"}:
            raise ValueError(f"Unsupported SSE method: {method}")
        if method == "tool_call" and not tool_id:
            raise ValueError("tool_call requires tool_id")
        payload = {
            "method": method,
            "session_id": self.session_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool_id": tool_id,
            "content": content,
            "data": data or {},
            "is_final": is_final,
        }
        return await self.publish(payload)

    @staticmethod
    def frame(seq, payload):
        data = json.dumps(payload, ensure_ascii=False, default=str)
        return f"event: data\nid: {seq}\ndata: {data}\n\n"

    async def publish(self, payload):
        self.message_counter += 1
        event = self.frame(self.message_counter, payload)
        self.events.append(payload)
        await self.queue.put(event)
        return event

    async def emit_thought_chunk(self, content: str, data: Optional[Dict[str, Any]] = None) -> str:
        return await self.emit("thought_chunk", content=content, data=data)

    async def emit_message_chunk(
        self, content: str, data: Optional[Dict[str, Any]] = None, is_final: bool = False
    ) -> str:
        return await self.emit("message_chunk", content=content, data=data, is_final=is_final)

    async def emit_tool_call(
        self, tool_id: str, tool_name: str, params: Dict[str, Any], task_id: str
    ) -> str:
        return await self.emit(
            "tool_call", tool_id=tool_id,
            data={"phase": "start", "tool_name": tool_name, "task_id": task_id, "params": params},
        )

    async def emit_tool_result(
        self, tool_id: str, tool_name: str, result: Dict[str, Any],
        execution_time: float, task_id: str
    ) -> str:
        return await self.emit(
            "tool_call", tool_id=tool_id,
            data={"phase": "result", "tool_name": tool_name, "task_id": task_id,
                  "result": result, "execution_time": execution_time},
        )

    async def emit_tool_error(
        self, tool_id: str, tool_name: str, error: Dict[str, Any], task_id: str
    ) -> str:
        return await self.emit(
            "tool_call", tool_id=tool_id,
            data={"phase": "error", "tool_name": tool_name, "task_id": task_id, "error": error},
        )

    def get_all_events(self):
        return self.events
