"""One turn's delegated tasks. Each child gets only its task, its own history and optional web tools."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Callable

import mcp_lite


def schema(name: str, description: str, properties: dict, *required: str) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(required)},
    }}


_TEXT = {"type": "string"}
_ID = {"id": _TEXT}
ASK_USER = schema("ask_user", "Ask a question and pause for the user's answer. Call this alone, before taking action.",
                  {"question": _TEXT, "options": {"type": "array", "items": _TEXT}}, "question")
TOOLS = {t["function"]["name"]: t for t in [
    schema("spawn_agent", "Delegate an independent task, returns id immediately. Use wait_agent before finishing.",
           {"task": _TEXT, "target": {"type": "string", "enum": ["configured", "parent"]}}, "task"),
    schema("list_agents", "List this reply's agents, states and results.", {}),
    schema("wait_agent", "Wait for the agent's result.", _ID, "id"),
    schema("send_message", "Send follow-up work to an agent using that agent's own history.",
           {**_ID, "message": _TEXT}, "id", "message"),
    schema("stop_agent", "Cancel one delegated task.", _ID, "id"),
]}


@dataclass
class Agent:
    id: str
    engine: str
    model: str
    task: str
    history: list[dict] = field(default_factory=list)
    inbox: list[str] = field(default_factory=list)
    job: asyncio.Task | None = None
    result: str = ""
    state: str = "running"

    def snapshot(self) -> dict:
        return {"id": self.id, "engine": self.engine, "model": self.model, "task": self.task,
                "state": self.state, "result": self.result}


class AgentPool:
    def __init__(self, emit: Callable, parent: tuple[str, str], target: tuple[str, str],
                 parallel: int, web: bool, num_ctx: int | None):
        self.emit = emit
        self.parent = parent
        self.target = target
        self.slots = asyncio.Semaphore(parallel)
        self.web = web
        self.num_ctx = num_ctx
        self.agents: dict[str, Agent] = {}
        self.closed = False
        self.remaining = 12

    def _snapshot(self) -> list[dict]:
        return [a.snapshot() for a in self.agents.values()]

    def _notify(self) -> None:
        self.emit({"type": "agents", "agents": self._snapshot()})

    async def call(self, name: str, args: dict[str, Any]) -> str:
        if self.closed:
            raise mcp_lite.ToolError("Agent session closed")
        if name == "list_agents":
            return json.dumps(self._snapshot(), ensure_ascii=False)
        if name in ("spawn_agent", "send_message"):
            text = args.get("task" if name == "spawn_agent" else "message")
            if not isinstance(text, str) or not text.strip() or len(text) > 12000:
                raise mcp_lite.ToolError("Provide a task of 1–12000 characters")
            if not self.remaining:
                raise mcp_lite.ToolError("Delegation limit reached. Finish using existing results.")
        if name == "spawn_agent":
            if len(self.agents) >= 4:
                raise mcp_lite.ToolError("Maximum four agents per turn")
            target = self.parent if args.get("target") == "parent" else self.target
            a = Agent(f"agent-{len(self.agents) + 1}", *target, text)
            self.agents[a.id] = a
        else:
            a = self.agents.get(str(args.get("id")))
            if a is None:
                raise mcp_lite.ToolError("Unknown agent id")
        if name in ("spawn_agent", "send_message"):
            if a.state == "stopped":
                raise mcp_lite.ToolError("Agent stopped")
            self.remaining -= 1
            a.inbox.append(text)
            if not a.job or a.job.done():
                a.state = "running"
                a.job = asyncio.create_task(self._work(a))
            self._notify()
        elif name == "wait_agent":
            # Cancelling the waiting MCP request must not cancel its child.
            await asyncio.shield(asyncio.gather(a.job, return_exceptions=True))
        elif name == "stop_agent":
            await self._stop(a)
        return json.dumps(a.snapshot(), ensure_ascii=False)

    async def _work(self, a: Agent) -> None:
        import chat
        try:
            while a.inbox:
                a.history.append({"role": "user", "content": a.inbox.pop(0)})
                a.result = ""
                async with self.slots, asyncio.timeout(300):
                    async for chunk in chat.run_chat(
                        a.model, list(a.history), False, None, web_enabled=self.web,
                        engine=a.engine, num_ctx=self.num_ctx,
                    ):
                        event = json.loads(chunk.removeprefix("data: "))
                        if event["type"] == "token":
                            a.result = (a.result + event["delta"])[:16000]
                        elif event["type"] == "error":
                            raise RuntimeError(event["message"])
                a.history.append({"role": "assistant", "content": a.result})
            a.state = "done"
        except asyncio.CancelledError:
            a.state = "stopped"
            raise
        except Exception as e:
            a.state = "failed"
            a.result = str(e) or type(e).__name__
            a.inbox.clear()
        finally:
            self._notify()

    async def _stop(self, a: Agent) -> None:
        if a.job and not a.job.done():
            a.state = "stopped"
            a.job.cancel()
            await asyncio.gather(a.job, return_exceptions=True)
            self._notify()

    async def close(self) -> None:
        self.closed = True
        await asyncio.gather(*(self._stop(a) for a in self.agents.values()))
