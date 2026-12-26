"""Run with backend/.venv/bin/python tests/browser_chat.py (frontend needs Playwright + Chromium)."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import uvicorn

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))
scratch = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=scratch.name, PYTHON_DOTENV_DISABLED="1", CUDA_VISIBLE_DEVICES="")
import booru_characters
with patch.object(booru_characters, "ensure_enriched", lambda: None):
    import main


# The database, run controls and SSE are real. Nothing in this test calls an upstream service.
gates = {}


@main.app.post("/test/next/{name}")
async def release(name: str):
    gates.setdefault(name, asyncio.Event()).set()


async def mock_chat(*, control, messages, **kwargs):
    def sse(kind, **fields):
        return "data: " + json.dumps({"type": kind, **fields}) + "\n\n"

    text = messages[-1]["content"]
    if text.startswith("hold"):
        yield sse("thinking", delta="thinking")
        await gates.setdefault(text, asyncio.Event()).wait()
    if text == "gallery":
        yield sse("tool_call", name="generate_image")
        await gates.setdefault("progress", asyncio.Event()).wait()
        yield sse("progress", value=0.55)
        yield sse("image", url="/images/mock.png", info="PRIVATE_IMG")
        yield sse("tool_call", name="civitai_model_examples")
        yield sse("gallery", title="examples", items=[{"index": i, "src": "/images/mock.png"} for i in range(12)])
        yield sse("skills", skills=["PRIVATE_SKILL"])
        await gates.setdefault("gallery", asyncio.Event()).wait()
    if text == "ask":
        text = await control.ask("Choose a colour", ["blue", "red"])
    if control.steering:
        text = control.take_input()
    yield sse("token", delta="result-" + text)
    yield sse("usage", prompt_tokens=4096, num_ctx=8192)
    yield sse("done")


main.chat_mod.run_chat = mock_chat
for conv in ["B", "A"]:
    main.conversations_store.upsert({
        "id": conv, "model": "mock", "title": conv,
        "messages": [{"role": "user", "id": f"{conv}{i}", "content": f"old-{conv}-{i}"} for i in range(45)],
    })
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
url = f"http://127.0.0.1:{sock.getsockname()[1]}"
server = uvicorn.Server(uvicorn.Config(main.app, log_level="error", lifespan="off"))
thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
thread.start()
try:
    for _ in range(150):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started
    subprocess.run(["node", "tests/chat-sessions.mjs"], cwd=root / "frontend", check=True, timeout=75,
                   env={**os.environ, "BACKEND_URL": url, "VITE_TMP": scratch.name + "/vite"})
finally:
    server.should_exit = True
    thread.join(3)
