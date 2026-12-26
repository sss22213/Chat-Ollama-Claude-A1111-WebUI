"""Offline lifecycle tests. Only a temporary three-page GGUF can be mapped."""
import asyncio
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
_scratch = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_scratch.name, PYTHON_DOTENV_DISABLED="1", CUDA_VISIBLE_DEVICES="")

import booru_characters
with patch.object(booru_characters, "ensure_enriched", lambda: None):
    import main
import ollama_client
import ollama_warm as warm

PAGE = mmap.PAGESIZE


def locked_bytes():
    with open("/proc/self/status") as status:
        return next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmLck:"))


@unittest.skipUnless(sys.platform == "linux", "mlock tests require Linux")
class LookupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "blobs").mkdir()
        self.blob = root / "blobs" / ("sha256-" + "a" * 64)
        tensor = b"per_layer_token_embd.weight"
        header = (struct.pack("<4sIQQQ", b"GGUF", 3, 1, 0, len(tensor)) + tensor
                  + struct.pack("<IQIQ", 1, 128, 0, 0))
        self.blob.write_bytes(header.ljust((len(header) + 31) // 32 * 32, b"\0") + bytes(2 * PAGE))
        self.enterContext(patch.object(warm, "OLLAMA_MODELS_DIR", str(root)))
        self.enterContext(patch.object(warm, "MIN_TABLE_BYTES", 512))
        self.enterContext(patch.object(warm, "CHUNK_BYTES", PAGE))
        self.memory = self.enterContext(patch.object(warm, "memory_available", return_value=4 << 30))
        self.url = self.enterContext(patch.object(warm.settings_store, "get_ollama_url", return_value="http://mock"))
        self.manager = warm.TableManager()
        self.enterContext(patch.object(warm, "manager", self.manager))
        self.running = [{"name": "qwen4:latest", "digest": "v1"}]
        self.shown = []
        self.before = locked_bytes()
        self.failed = set()

    def mock_ollama(self, request):
        if request.method == "GET" and request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": self.running})
        if request.method == "POST" and request.url.path == "/api/show":
            model = json.loads(request.content)["model"]
            self.shown.append(model)
            if model in self.failed:
                return httpx.Response(503)
            source = f"FROM /opt/ollama/blobs/{self.blob.name}\nFROM /opt/blobs/../../invalid\n"
            return httpx.Response(200, json={"modelfile": source})
        raise AssertionError(f"unexpected network call {request}")

    async def start(self):
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.mock_ollama)))
        # Drive the polls explicitly so each lifecycle transition is deterministic.
        with patch.object(self.manager, "_watch", AsyncMock()):
            await self.manager.start()
        self.addAsyncCleanup(self.manager.close)

    async def drain(self):
        await asyncio.get_running_loop().run_in_executor(self.manager._pool, lambda: None)

    async def refresh(self):
        await self.manager.refresh(self.client)
        await self.drain()
        return self.manager.status()["tables"]

    def check_lock_support(self):
        limit = warm._memlock_limit()
        if limit is not None and limit < self.before + 3 * PAGE:
            self.skipTest("requires permission to lock three pages")

    async def test_real_shared_mapping_once_per_load_and_unmap(self):
        self.check_lock_support()
        await self.start()
        self.running.append({"model": "alias"})
        reader = self.enterContext(patch.object(warm, "read_tables", wraps=warm.read_tables))
        tables = await self.refresh()
        self.assertEqual(tables, [{"models": ["qwen4", "alias"], "state": "locked",
                                   "total_bytes": 3 * PAGE, "locked_bytes": 3 * PAGE, "detail": ""}])
        self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
        mapping = next(s for s in Path("/proc/self/maps").read_text().splitlines() if str(self.blob) in s)
        self.assertIn("r--s", mapping)
        for _ in range(3):
            with self.manager.using("qwen4"):
                self.assertEqual(await self.refresh(), tables)
        self.assertEqual(self.shown, ["qwen4:latest", "alias"])
        reader.assert_called_once_with(self.blob)
        self.running.pop()
        self.assertEqual((await self.refresh())[0]["models"], ["qwen4"])
        self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
        self.running = None
        self.assertEqual(await self.refresh(), [])
        self.assertEqual(locked_bytes(), self.before)
        self.assertNotIn(str(self.blob), Path("/proc/self/maps").read_text())
        self.running = [{"model": "qwen4"}]
        await self.refresh()
        self.assertEqual(reader.call_count, 2)
        await self.manager.close()
        self.assertEqual(locked_bytes(), self.before)

    async def test_switch_waits_for_last_chat_and_stays_released(self):
        self.check_lock_support()
        await self.start()
        await self.refresh()
        with self.manager.using("qwen4"):
            with self.manager.using("qwen4:latest"):
                await main.ollama_selection(main.OllamaSelection(previous="qwen4", current="other"))
                self.assertEqual((await self.refresh())[0]["state"], "locked")
            self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
        self.assertEqual(await self.refresh(), [])
        self.assertEqual(locked_bytes(), self.before)
        self.manager.switch("other", "qwen4")
        self.assertEqual((await self.refresh())[0]["state"], "locked")
        self.assertEqual(len(self.shown), 1)
        self.manager.switch("qwen4", "")
        self.assertEqual(await self.refresh(), [])

    async def test_switch_can_use_capacity_released_by_last_chat(self):
        self.check_lock_support()
        await self.start()
        self.enterContext(patch.object(warm, "_memlock_limit", return_value=self.before + 3 * PAGE))
        reader = self.enterContext(patch.object(warm, "read_tables", wraps=warm.read_tables))
        await self.refresh()
        with self.manager.using("qwen4"):
            self.manager.switch("qwen4", "other")
            next_blob = self.blob.with_name("sha256-" + "b" * 64)
            next_blob.write_bytes(self.blob.read_bytes())
            self.blob = next_blob
            self.running.append({"name": "other"})
            with self.assertLogs("webui", level="WARNING"):
                self.assertEqual([t["state"] for t in await self.refresh()], ["locked", "fallback"])
            self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
            with self.manager.using("other"):
                self.assertEqual(len(await self.refresh()), 2)
        result = await self.refresh()
        self.assertEqual([t["models"] for t in result], [["other"]])
        self.assertEqual(result[0]["state"], "locked")
        self.assertEqual(result[0]["detail"], "")
        self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
        self.assertEqual(reader.call_count, 2)

    async def test_pre_reload_poll_does_not_revive_a_stale_blob(self):
        await self.start()
        started, resume = asyncio.Event(), asyncio.Event()

        async def slow_show(request):
            if request.url.path == "/api/show":
                started.set()
                await resume.wait()
            return self.mock_ollama(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(slow_show)) as client:
            poll = asyncio.create_task(self.manager.refresh(client))
            await asyncio.wait_for(started.wait(), 2)
            with self.manager.reloading("qwen4"):
                self.running = []
            resume.set()
            await poll
        await self.drain()
        self.assertEqual(self.manager.status()["tables"], [])
        self.assertEqual(locked_bytes(), self.before)

    async def test_explicit_reload_and_changed_digest(self):
        await self.start()
        await self.refresh()

        async def mock_reload(*_):
            self.assertEqual(await self.refresh(), [])
            self.assertEqual(locked_bytes(), self.before)
            return {"model": "qwen4"}

        with patch.object(ollama_client, "reload_model", mock_reload):
            await main.ollama_reload(main.OllamaReloadRequest(model="qwen4"))
        self.assertEqual(len(await self.refresh()), 1)
        replacement = self.blob.with_name("sha256-" + "b" * 64)
        replacement.write_bytes(self.blob.read_bytes())
        old = self.blob
        self.blob = replacement
        self.running[0]["digest"] = "v2"
        self.assertEqual(len(await self.refresh()), 1)
        self.assertEqual(len(self.shown), 3)
        self.assertNotIn(str(old), Path("/proc/self/maps").read_text())
        self.url.return_value = "http://another-source"
        self.running = []
        self.assertEqual(await self.refresh(), [])
        self.assertEqual(locked_bytes(), self.before)

    async def test_failed_show_cannot_keep_a_different_unloaded_model_locked(self):
        await self.start()
        await self.refresh()
        self.failed.add("other")
        self.running = [{"name": "other"}]
        with self.assertLogs("webui", level="WARNING"):
            self.assertEqual(await self.refresh(), [])
        self.assertEqual(locked_bytes(), self.before)
        self.failed.clear()
        self.assertEqual((await self.refresh())[0]["models"], ["other"])

    async def test_preflight_refuses_low_ram_or_low_memlock_before_mapping(self):
        await self.start()
        with patch.object(warm._LinuxMemory, "map") as mapping, self.assertLogs("webui", level="WARNING"):
            self.memory.return_value = warm.MEMORY_RESERVE
            result = (await self.refresh())[0]
            self.assertEqual(result["state"], "fallback")
            self.assertIn("insufficient RAM", result["detail"])
            self.memory.return_value = 4 << 30
            self.assertEqual((await self.refresh())[0], result)
            with self.manager.reloading("qwen4"):
                pass
            with patch.object(warm, "_memlock_limit", return_value=0):
                self.assertIn("memlock limit", (await self.refresh())[0]["detail"])
            mapping.assert_not_called()

    async def test_partial_lock_failure_rolls_back_without_retry(self):
        self.check_lock_support()
        await self.start()
        original = warm._LinuxMemory.lock
        calls = []

        def fail_second(obj, address, size):
            calls.append(locked_bytes())
            if len(calls) == 2:
                raise OSError("second chunk failed")
            original(obj, address, size)

        with patch.object(warm._LinuxMemory, "lock", fail_second), self.assertLogs("webui", level="WARNING"):
            result = (await self.refresh())[0]
            self.assertEqual((await self.refresh())[0], result)
        self.assertEqual(calls, [self.before, self.before + PAGE])
        self.assertEqual(result["state"], "fallback")
        self.assertEqual(result["locked_bytes"], 0)
        self.assertEqual(locked_bytes(), self.before)
        self.assertNotIn(str(self.blob), Path("/proc/self/maps").read_text())

    async def test_chat_proceeds_while_lock_pending_and_switch_cancels_worker(self):
        self.check_lock_support()
        await self.start()
        started, release = threading.Event(), threading.Event()
        original = warm._LinuxMemory.lock
        calls = []

        def slow_lock(obj, address, size):
            calls.append(address)
            original(obj, address, size)
            started.set()
            if not release.wait(5):
                raise TimeoutError("chat waited for mlock")

        async def mock_stream(*args, **kwargs):
            yield {"message": {"content": "hello"}}

        async def reply():
            req = main.ChatRequest(model="qwen4", messages=[{"role": "user", "content": "hi"}],
                                   tools_enabled=False)
            response = await main.chat(req)
            return [json.loads(chunk.removeprefix("data: ")) async for chunk in response.body_iterator]

        self.enterContext(patch.object(ollama_client, "model_supports_vision", AsyncMock(return_value=False)))
        self.enterContext(patch.object(ollama_client, "model_supports_tools", AsyncMock(return_value=False)))
        self.enterContext(patch.object(ollama_client, "chat_stream", mock_stream))
        with patch.object(warm._LinuxMemory, "lock", slow_lock):
            try:
                await self.manager.refresh(self.client)
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertEqual((await main.ollama_lookup())["tables"][0]["state"], "locking")
                replies = await asyncio.wait_for(asyncio.gather(reply(), reply()), 2)
                for events in replies:
                    self.assertEqual(events, [{"type": "token", "delta": "hello"}, {"type": "done"}])
                self.manager.switch("qwen4", "other")
            finally:
                release.set()
                await self.drain()
        self.assertEqual(len(calls), 1)
        self.assertEqual(locked_bytes(), self.before)
        self.assertNotIn(str(self.blob), Path("/proc/self/maps").read_text())

    async def test_small_and_invalid_files_never_map(self):
        await self.start()
        with patch.object(warm._LinuxMemory, "map") as mapping:
            with patch.object(warm, "MIN_TABLE_BYTES", 1 << 30):
                self.assertEqual((await self.refresh())[0]["state"], "small")
            self.blob.write_bytes(b"bad!")
            with self.manager.reloading("qwen4"):
                pass
            with self.assertLogs("webui", level="WARNING"):
                self.assertEqual((await self.refresh())[0]["state"], "fallback")
            mapping.assert_not_called()

    async def test_background_observer_uses_only_metadata_and_stops_on_shutdown(self):
        self.check_lock_support()
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.mock_ollama))
        with patch.object(httpx, "AsyncClient", return_value=client), patch.object(warm, "POLL_SECONDS", 0.02):
            async with main.lifespan(main.app):
                async with asyncio.timeout(2):
                    while locked_bytes() == self.before:
                        await asyncio.sleep(0.005)
                await self.drain()
                status = await main.ollama_lookup()
                self.assertTrue(status["enabled"])
                self.assertEqual(status["tables"][0]["locked_bytes"], 3 * PAGE)
                self.running = []
                async with asyncio.timeout(2):
                    while locked_bytes() != self.before:
                        await asyncio.sleep(0.005)
                self.assertEqual(self.shown, ["qwen4:latest"])
        self.assertFalse((await main.ollama_lookup())["enabled"])
        self.assertTrue(client.is_closed)

    async def test_no_mount_no_polling(self):
        with patch.object(warm, "OLLAMA_MODELS_DIR", ""), patch.object(self.manager, "_watch") as watch:
            async with main.lifespan(main.app):
                self.assertFalse((await main.ollama_lookup())["enabled"])
                watch.assert_not_called()

    async def test_connection_grace_avoids_reloading_after_short_outage(self):
        self.check_lock_support()
        failed = asyncio.Event()

        def offline_after_first_poll(request):
            if self.shown and request.url.path == "/api/ps":
                failed.set()
                raise httpx.ConnectError("offline", request=request)
            return self.mock_ollama(request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(offline_after_first_poll))
        with patch.object(httpx, "AsyncClient", return_value=client), patch.object(warm, "POLL_SECONDS", 0.02):
            async with main.lifespan(main.app):
                await asyncio.wait_for(failed.wait(), 2)
                await self.drain()
                self.assertEqual(locked_bytes(), self.before + 3 * PAGE)
                with self.assertLogs("webui", level="WARNING"):
                    self.manager._last_ok -= warm.OFFLINE_GRACE + 1
                    self.manager._wake.set()
                    async with asyncio.timeout(2):
                        while locked_bytes() != self.before:
                            await asyncio.sleep(0.005)
                self.assertEqual(self.manager.status()["tables"], [])


if __name__ == "__main__":
    unittest.main()
