"""Offline integration tests for chat controls, gateway and independent background runs."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
_scratch = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_scratch.name, PYTHON_DOTENV_DISABLED="1", CUDA_VISIBLE_DEVICES="")

import booru_characters
with patch.object(booru_characters, "ensure_enriched", lambda: None):
    import main
import chat
import chat_runs
import conversations_store
import tool_gateway
from chat_agents import AgentPool
from fastapi import HTTPException


def tool(name, **args):
    return {"function": {"name": name, "arguments": args}}


async def wait_until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.005)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(chat, "_current_checkpoint", AsyncMock(return_value="")))
        self.enterContext(patch.object(chat.strata_client, "context_length", AsyncMock(return_value=8192)))
        for client in (chat.ollama_client, chat.strata_client):
            self.enterContext(patch.object(client, "model_supports_tools", AsyncMock(return_value=True)))
            self.enterContext(patch.object(client, "model_supports_vision", AsyncMock(return_value=False)))
            self.enterContext(patch.object(client, "chat_stream", self.stream))
        self.image = self.enterContext(patch.object(chat, "_run_tool", side_effect=AssertionError("external tool")))
        self.requests = []
        self.responses = []
        self.runs = []

    async def asyncTearDown(self):
        for run in self.runs:
            chat_runs.cancel(run.conv_id)
            await asyncio.wait_for(run.task, 3)
            conversations_store.delete(run.conv_id)

    async def stream(self, model, messages, **kwargs):
        self.requests.append((model, list(messages), kwargs["tools"]))
        message = self.responses.pop(0)
        yield {"message": message}
        if message.get("content") == "partial":
            await self.release.wait()
            yield {"message": {"content": "stale"}}

    async def start(self, cid="a", text="help", **kwargs):
        conversations_store.upsert({"id": cid, "messages": [{"id": "reply", "role": "assistant"}]})
        req = main.ChatRequest(model="mock", messages=[{"role": "user", "content": text}],
                               conversation_id=cid, message_id="reply", **kwargs)
        await main.chat(req)
        run = chat_runs.get(cid)
        self.runs.append(run)
        return run

    async def test_question_barrier_and_snapshot(self):
        self.responses = [{"tool_calls": [tool("generate_image"), tool("ask_user", question="Style?", options=["Ink"])]},
                          {"content": "done"}]
        run = await self.start()
        await wait_until(lambda: run.answer)
        self.assertTrue(run.timer.cancelled())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual([t["function"]["name"] for t in self.requests[0][2]], ["generate_image", "ask_user"])
        events = chat_runs.follow(run, snapshot=True)
        snapshot = json.loads((await anext(events)).removeprefix("data: "))
        q = snapshot["message"]["question"]
        self.assertEqual(q["options"], ["Ink"])
        self.assertTrue(main.list_conversations()[0]["running"])
        for mid, qid in (("wrong", q["id"]), ("reply", None), ("reply", "stale")):
            with self.assertRaises(HTTPException) as caught:
                await main.chat_run_input("a", main.RunInput(message_id=mid, text="bad", question_id=qid))
            self.assertEqual(caught.exception.status_code, 409)
        answer = main.RunInput(message_id="reply", question_id=q["id"], text="watercolor")
        await main.chat_run_input("a", answer)
        with self.assertRaises(HTTPException):
            await main.chat_run_input("a", answer)
        await asyncio.wait_for(run.task, 3)
        self.assertEqual(self.requests[1][1][-1]["content"], "watercolor")
        saved = conversations_store.get("a")["messages"][-1]
        self.assertEqual(saved["inputs"], [{"question": "Style?", "text": "watercolor", "at": 0, "imageCount": 0}])
        self.assertIsNone(saved["question"])
        self.assertEqual(saved["content"], "done")
        self.image.assert_not_called()
        self.assertTrue(any('"type": "input"' in s for s in [s async for s in events]))

    async def test_plain_image_question_not_nudged(self):
        self.responses = [{"content": "要水彩還是油畫？"}, {"content": "ok"}]
        run = await self.start(text="幫我畫一隻貓，先詢問風格", engine="strata")
        await wait_until(lambda: run.answer)
        self.assertEqual(len(self.requests), 1)
        run.submit("reply", "不要畫了", run.message["question"]["id"])
        await asyncio.wait_for(run.task, 3)
        self.assertEqual(self.requests[-1][1][-1], {"role": "user", "content": "不要畫了"})
        self.image.assert_not_called()

    async def test_plain_question_blocks_speculative_tool_in_same_chunk(self):
        self.responses = [{"content": "Ready?", "tool_calls": [tool("generate_image")]}, {"content": "stopped"}]
        run = await self.start()
        await wait_until(lambda: run.answer)
        run.submit("reply", "no", run.message["question"]["id"])
        await asyncio.wait_for(run.task, 3)
        self.image.assert_not_called()
        self.assertEqual(run.message["content"], "Ready?\n\nstopped")

    async def test_steering_and_independent_cancellation(self):
        self.release = asyncio.Event()
        self.responses = [{"content": "partial"}, {"tool_calls": [tool("ask_user", question="Pause?")]},
                          {"content": "revised"}]
        a = await self.start("a")
        await wait_until(lambda: a.message["content"])
        b = await self.start("b")
        await wait_until(lambda: b.answer)
        with self.assertRaises(HTTPException):
            await main.chat_run_cancel("a", "old-id")
        await main.chat_run_cancel("b", "reply")
        await asyncio.wait_for(b.task, 3)
        self.assertFalse(a.task.done())
        self.assertIsNone(b.message["question"])
        self.assertTrue(b.message["cancelled"])
        a.submit("reply", "change course", None)
        self.release.set()
        await asyncio.wait_for(a.task, 3)
        self.assertEqual(a.message["content"], "partial\n\nrevised")
        self.assertEqual(self.requests[-1][1][-1]["content"], "change course")
        self.assertEqual(a.message["inputs"][0]["at"], len("partial"))

    async def test_cli_closes_session_before_wait_and_reopens(self):
        calls = []

        async def cli(model, messages, system, **kwargs):
            calls.append(messages)
            token = kwargs["mcp_url"].rsplit("/", 1)[1]
            if len(calls) == 1:
                ctx = tool_gateway._sessions[token]
                server = await tool_gateway._server(ctx)
                await server.call_local("ask_user", {"question": "Size?"})
                await asyncio.Event().wait()
            yield {"type": "text", "delta": "finished"}

        self.enterContext(patch.object(chat.CLI_CLIENTS["codex"], "chat_stream", cli))
        sessions = set(tool_gateway._sessions)
        run = await self.start(engine="codex", tools_enabled=False)
        await wait_until(lambda: run.answer)
        self.assertEqual(set(tool_gateway._sessions), sessions)
        run.submit("reply", "large", run.message["question"]["id"])
        await asyncio.wait_for(run.task, 3)
        self.assertEqual(calls[-1][-1]["content"], "large")
        self.assertEqual(run.message["content"].strip(), "finished")
        self.assertEqual(set(tool_gateway._sessions), sessions)

    async def test_cli_steering_waits_for_active_tool_and_blocks_old_calls(self):
        active = asyncio.Event()
        release = asyncio.Event()
        blocked = []
        calls = []

        async def lookup(*args, **kwargs):
            active.set()
            await release.wait()
            yield "lookup result"

        async def cli(model, messages, system, **kwargs):
            calls.append(messages)
            if len(calls) == 1:
                token = kwargs["mcp_url"].rsplit("/", 1)[1]
                server = await tool_gateway._server(tool_gateway._sessions[token])
                await server.call_local("web_search", {"query": "first"})
                blocked.append(await server.call_local("web_search", {"query": "obsolete"}))
                await asyncio.Event().wait()
            yield {"type": "text", "delta": "revised"}

        self.enterContext(patch.object(chat, "_run_tool", lookup))
        self.enterContext(patch.object(chat.CLI_CLIENTS["codex"], "chat_stream", cli))
        run = await self.start(engine="codex", tools_enabled=False, web_enabled=True)
        await asyncio.wait_for(active.wait(), 3)
        run.submit("reply", "redirect", None)
        await asyncio.sleep(0.02)
        self.assertEqual(len(calls), 1)
        release.set()
        await asyncio.wait_for(run.task, 3)
        self.assertTrue(blocked[0]["isError"])
        self.assertEqual(calls[-1][-1]["content"], "redirect")
        self.assertEqual(run.message["content"], "revised")

    async def test_no_reactivation_of_timer_after_cancelling_question(self):
        self.responses = [{"tool_calls": [tool("ask_user", question="Choose?")]}]
        run = await self.start()
        await wait_until(lambda: run.answer)
        chat_runs.cancel(run.conv_id)
        await asyncio.wait_for(run.task, 3)
        self.assertTrue(run.timer.cancelled())
        self.assertIsNone(run.answer)
        self.assertIsNone(chat_runs.get(run.conv_id))
        self.assertTrue(conversations_store.get(run.conv_id)["messages"][-1]["cancelled"])

    async def test_real_gateway_delegation_no_recursion(self):
        self.responses = [{"tool_calls": [tool("spawn_agent", task="proofread"), tool("wait_agent", id="agent-1")]},
                          {"content": "child result"}, {"content": "final"}]
        run = await self.start(text="private parent context", tools_enabled=False,
                               agent_config={"enabled": True, "model": "child", "engine": "strata", "web": True})
        await asyncio.wait_for(run.task, 3)
        self.assertEqual([r[0] for r in self.requests], ["mock", "child", "mock"])
        self.assertIsNone(self.requests[1][2])
        self.assertEqual(self.requests[1][1], [{"role": "user", "content": "proofread"}])
        self.assertIn("child result", self.requests[2][1][-1]["content"])
        self.assertEqual(run.message["agents"][0]["state"], "done")
        self.assertEqual(run.message["content"], "final")

    async def test_parallel_limit_followup_and_cleanup(self):
        self.release = asyncio.Event()
        self.responses = [{"content": "partial"} for _ in range(3)]
        pool = AgentPool(lambda e: None, ("ollama", "parent"), ("ollama", "child"), 2, False, 8192)
        self.addAsyncCleanup(pool.close)
        for i in range(3):
            await pool.call("spawn_agent", {"task": f"job-{i}"})
        await wait_until(lambda: len(self.requests) == 2)
        await pool.call("stop_agent", {"id": "agent-1"})
        await wait_until(lambda: len(self.requests) == 3)
        await pool.call("send_message", {"id": "agent-2", "message": "one more"})
        self.responses.append({"content": "revised"})
        self.release.set()
        result = json.loads(await asyncio.wait_for(pool.call("wait_agent", {"id": "agent-2"}), 3))
        self.assertEqual(result["result"], "revised")
        self.assertEqual(self.requests[-1][1][-1]["content"], "one more")
        self.assertEqual(json.loads(await pool.call("list_agents", {}))[0]["state"], "stopped")
        self.release.clear()
        self.responses.append({"content": "partial"})
        await pool.call("spawn_agent", {"task": "pending"})
        await wait_until(lambda: len(self.requests) == 5)
        await pool.close()
        self.assertTrue(all(a.job.done() for a in pool.agents.values()))
        self.assertEqual(pool.agents["agent-4"].state, "stopped")
