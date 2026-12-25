"""Offline regression tests. Run with backend/.venv/bin/python -m unittest discover -s tests."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
_scratch = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _scratch.name
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import chat
import claude_client
import codex_client
import comic
import gemini_client as gemini
import langgraph_exec
import main
import skill_router
import story
import tool_gateway
from langgraph_runtime import webui_app


# A real subprocess, without credentials, network access or a model request.
_FAKE = r"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

assert 'A1111_MCP_TOKEN' not in os.environ
assert Path.cwd() == Path.home() / 'work'
assert not list(Path.cwd().iterdir())
if sys.argv[1] == 'models':
    print("gemini-4-neon-high\tGemini Neon (High)")
    print("gemini-4-neon-low\tGemini Neon (Low)")
    print("gemini-pro-orchestrator\tOrchestrator (Carbon)")
    print("claude-sonnet-5-5-low\tClaude Sonnet")
    sys.exit(0)
assert '--sandbox' in sys.argv
assert '--include-default-customizations=false' in sys.argv

def send(**obj):
    print(json.dumps({'jsonrpc':'2.0', **obj}), flush=True)

def event(kind, **kwargs):
    send(method="session/update", params={"sessionId":"s", "update":{"sessionUpdate":kind, **kwargs}})

for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg['method'], msg['params']
    result = {}
    if method == 'initialize':
        result = {'protocolVersion':1}
    if method == 'session/new':
        assert params['cwd'] == os.getcwd()
        assert 'systemPrompt' in params['_meta']['antigravity']
        servers = params['mcpServers']
        result = {'sessionId':'s','models':{'availableModels':[{'modelId':'gemini-4-neon-low'}]}}
    if method == 'session/set_model':
        assert params == {'sessionId':'s','modelId':'gemini-4-neon-low'}
    if method == 'session/prompt':
        prompt = params['prompt']
        text = prompt[0]['text']
        if 'wait-forever' in text:
            event('agent_message_chunk', content={'text':str(Path.home())})
            time.sleep(30)
        if 'check-vision' in text:
            assert 'Assistant: hi' in text
            assert prompt[1] == {'type':'image','mimeType':'image/png','data':'iVBORx'}
        if servers:
            assert servers[0]['name'] == 'webui' and servers[0]['type'] == 'http'
            for name, expected in [('run_command','no'),('call_mcp_tool','yes')]:
                send(id='req',method='session/request_permission',params={
                    'sessionId':'s','toolCall':{'name':name,'rawInput':{'ServerName':'webui'}},
                    'options':[{'kind':'allow_once','optionId':'yes'},{'kind':'reject_once','optionId':'no'}]})
                reply = json.loads(sys.stdin.readline())
                assert reply['result']['outcome']['optionId'] == expected
        event('agent_thought_chunk', content={'text':'summary'})
        event('agent_message_chunk', content={'text':'Hello '})
        event('agent_message_chunk', content={'text':'Gemini'})
        event('usage_update',used=44,size=500000)
        result = {'stopReason':'end_turn'}
    send(id=msg['id'],result=result)
"""


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cli = self.root / "agy"
        self.cli.write_text(_FAKE)
        self.cli.chmod(0o700)
        for suffix in ("", "-session"):
            (self.root / (gemini._AUTH + suffix)).touch()
        self.enterContext(
            patch.multiple(
                gemini,
                GEMINI_BIN=str(self.cli),
                GEMINI_CREDS_DIR=self.root,
                GEMINI_MODELS=[],
                _cache=None,
                _expires=0,
            )
        )
        self.enterContext(patch.dict(os.environ, A1111_MCP_TOKEN="do-not-inherit"))
        self.model = "gemini-4-neon"

    async def test_catalog_and_pins(self):
        models = await main.models("gemini")
        self.assertEqual([m["name"] for m in models], [self.model, "gemini-pro-orchestrator"])
        self.assertEqual(models[0]["efforts"], ["low", "high"])
        self.assertEqual(models[0]["label"], "Gemini Neon")
        self.assertEqual(models[1]["efforts"], [])
        with patch.object(gemini, "GEMINI_MODELS", [self.model]):
            self.assertEqual(await gemini.list_models(), [models[0]])
        self.cli.unlink()
        self.assertFalse(gemini.available())
        self.assertEqual(await main.models("gemini"), [])

    async def test_handle_outage_and_recover(self):
        self.cli.write_text("#!/bin/sh\nexit 1\n")
        with self.assertLogs("gemini_client", level="WARNING"):
            offline = await gemini.list_models()
        self.assertEqual(len(offline), 6)
        self.cli.write_text(_FAKE)
        fresh = await gemini.list_models(refresh=True)
        self.assertEqual(len(fresh), 2)
        self.cli.write_text("#!/bin/sh\nexit 1\n")
        with self.assertLogs("gemini_client", level="WARNING"):
            self.assertEqual(await gemini.list_models(refresh=True), fresh)

    async def test_workflow_with_native_mcp(self):
        before = set(tool_gateway._sessions)
        emit = AsyncMock()
        result = await langgraph_exec.chat_agent(
            {"messages": [{"role": "user", "content": "test"}], "names": ["generate_image"]},
            {"engine": "gemini", "model": self.model, "effort": "low"},
            "test_node",
            emit,
        )
        self.assertEqual(result["text"], "Hello Gemini")
        self.assertEqual(set(tool_gateway._sessions), before)
        self.assertEqual(emit.await_args_list[0].args[0]["tools"], 1)

    async def test_image_story(self):
        result = await story.from_image(engine="gemini", model=self.model, images=["iVBORx"])
        self.assertEqual(result["story"], "Hello Gemini")

    async def test_missing_login(self):
        (self.root / (gemini._AUTH + "-session")).unlink()
        self.assertFalse(gemini.available())
        with self.assertRaisesRegex(RuntimeError, "agy login"):
            await gemini.chat_once(self.model, [], "")

    async def test_mcp_vision_stream_and_usage(self):
        messages = [
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "check-vision", "images": ["iVBORx"]},
        ]
        before = set(tool_gateway._sessions)
        stream = chat.run_chat(
            self.model, messages, False, {}, web_enabled=True, engine="gemini", effort="low"
        )
        events = [json.loads(line.removeprefix("data: ")) async for line in stream]
        self.assertEqual([e["type"] for e in events], ["token", "token", "usage", "done"], events)
        self.assertEqual(events[-2], {"type": "usage", "prompt_tokens": 44, "num_ctx": 500000})
        self.assertEqual(set(tool_gateway._sessions), before)

    async def test_effort_fallback_and_thinking(self):
        events = [e async for e in gemini.chat_stream(self.model, [], "", think=True, effort="xhigh")]
        self.assertEqual(events[0], {"type": "thinking", "delta": "summary"})
        self.assertEqual(await gemini.chat_once(self.model, [], ""), "Hello Gemini")
        with self.assertRaisesRegex(RuntimeError, "無法使用"):
            await gemini.chat_once("gemini-unavailable", [], "")

    async def test_cancellation_cleans_home(self):
        stream = gemini.chat_stream(self.model, [{"role": "user", "content": "wait-forever"}], "")
        work = Path((await anext(stream))["delta"])
        self.assertTrue(work.exists())
        await asyncio.wait_for(stream.aclose(), timeout=3)
        self.assertFalse(work.exists())

    async def test_one_shot_paths(self):
        with patch.object(gemini, "chat_once", AsyncMock(return_value="ok")) as once:
            self.assertTrue(await comic._can_see("gemini", self.model))
            self.assertEqual(await comic.ask("gemini", self.model, "", "story", ["img"]), "ok")
            self.assertEqual(once.await_args.args[1][0]["images"], ["img"])
            self.assertEqual(await skill_router._ask("gemini", self.model, "", "route", None), "ok")
            summary = await main.compact(
                main.CompactRequest(
                    engine="gemini", model=self.model, messages=[{"role": "user", "content": "text"}]
                )
            )
            self.assertEqual(summary["summary"], "ok")
            self.assertTrue(webui_app._cli_engine("gemini"))
            self.assertEqual(
                await langgraph_exec.llm_once(
                    "gemini", self.model, [], None, num_ctx=None, think=False, effort="high"
                ),
                "ok",
            )
            self.assertEqual(once.await_args.kwargs["effort"], "high")

    def test_deny_unrelated_permissions(self):
        for server, enabled in [("webui", False), ("other", True)]:
            params = {
                "toolCall": {"name": "call_mcp_tool", "rawInput": {"ServerName": server}},
                "options": [{"kind": "allow_once", "optionId": "yes"}],
            }
            self.assertEqual(gemini._permission(params, enabled)["outcome"]["outcome"], "cancelled")


class CatalogTests(unittest.TestCase):
    def test_codex_offline(self):
        with (
            patch.dict(os.environ, CODEX_MODELS=""),
            patch.object(codex_client, "_cached_models", return_value=[]),
        ):
            models = {m["name"]: m for m in codex_client.list_models()}
            self.assertEqual(len(models), 9)
            self.assertIn("persistent", models["gpt-6.3-astra"]["efforts"])
            self.assertNotIn("persistent", models["gpt-6.2-astra"]["efforts"])
            self.assertNotIn("ultra", models["gpt-6-luna"]["efforts"])
            self.assertEqual(codex_client.context_length_for("gpt-6.2-sol"), 500000)
            self.assertIn(
                "model_reasoning_effort=persistent", codex_client._reasoning_cfg(False, "persistent")
            )

    def test_codex_cache_and_hidden_entries(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CODEX_HOME=folder, CODEX_MODELS=""),
        ):
            Path(folder, "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "test",
                                "context_window": 1000,
                                "supported_reasoning_levels": [{"effort": "low"}],
                            },
                            {"slug": "private", "visibility": "hide"},
                            {"slug": "codex-auto-review"},
                        ]
                    }
                )
            )
            models = codex_client.list_models()
            self.assertEqual([m["name"] for m in models], ["test"])
            self.assertEqual(models[0]["efforts"], ["low"])
            self.assertEqual(codex_client.context_length_for("test"), 1000)

    def test_claude_aliased_and_pinned(self):
        self.assertEqual(claude_client.model_info("fable"), ("Fable 5.2", 1000000))
        self.assertEqual(claude_client.model_info("haiku"), ("Haiku 5.5", 1000000))
        self.assertEqual(claude_client.clamp_effort("claude-opus-4-6", "xhigh"), "high")
        self.assertIsNone(claude_client.clamp_effort("claude-haiku-4-5", "high"))
