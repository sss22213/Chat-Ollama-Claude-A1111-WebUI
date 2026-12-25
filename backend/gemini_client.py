"""Google Gemini via the signed-in Antigravity CLI (agy 1.6.4, ACP over stdio)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import tempfile
import time
from typing import Any, AsyncIterator

from cli_prompt import build_prompt, guess_media_type
from config import GEMINI_BIN, GEMINI_CONTEXT_LENGTH, GEMINI_CREDS_DIR, GEMINI_MODELS, GEMINI_TIMEOUT

log = logging.getLogger(__name__)
_AUTH = "antigravity-oauth-token-unified"
_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
# agy models (2026-12-25). Use only when discovery is temporarily unavailable.
_FALLBACK = {
    "gemini-4-neon": ("Gemini Neon", ("low", "medium", "high", "xhigh")),
    "gemini-4-carbon": ("Gemini Carbon", ("low", "medium", "high")),
    "gemini-helium": ("Gemini Helium", ("low", "medium", "high", "xhigh")),
    "gemini-4-hydrogen": ("Gemini Hydrogen", ("low", "medium", "high", "xhigh")),
    "gemini-pro-orchestrator-neon": ("Orchestrator (Neon)", ()),
    "gemini-pro-orchestrator": ("Orchestrator (Carbon)", ()),
}
_cache: list[dict[str, Any]] | None = None
_expires = 0.0
_lock = asyncio.Lock()


def available() -> bool:
    return bool(shutil.which(GEMINI_BIN)) and all(
        (GEMINI_CREDS_DIR / name).is_file() for name in (_AUTH, _AUTH + "-session")
    )


def context_length_for(model: str) -> int:
    return GEMINI_CONTEXT_LENGTH


@contextlib.asynccontextmanager
async def _run(*args: str):
    """Isolate agy's history, settings, MCP schemas and workspace for each request."""
    if not available():
        raise RuntimeError("找不到 agy 或登入資料，請先執行 agy login 並確認 Gemini 掛載設定。")
    with tempfile.TemporaryDirectory(prefix="webui-agy-") as tmp:
        home = Path(tmp)
        auth_dir = home / ".gemini" / "antigravity-cli"
        auth_dir.mkdir(parents=True, mode=0o700)
        for name in (_AUTH, _AUTH + "-session"):
            (auth_dir / name).symlink_to(GEMINI_CREDS_DIR / name)
        work = home / "work"
        work.mkdir()
        # agy uses SSH_CONNECTION to recognize a headless host and select file-based login.
        # Avoid passing unrelated API keys, CLI configuration or proxy credentials.
        env = {
            k: os.environ[k]
            for k in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSH_CONNECTION")
            if k in os.environ
        }
        env["HOME"] = tmp
        proc = await asyncio.create_subprocess_exec(
            shutil.which(GEMINI_BIN) or GEMINI_BIN,
            *args,
            cwd=work,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=64 * 1024 * 1024,
        )
        try:
            yield proc, work
        finally:
            if proc.returncode is None:
                # A completed session exits on EOF. Cancelling an active turn must also
                # stop any remaining CLI children before the temporary home is removed.
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 0.5)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    await proc.communicate()


def _catalog(rows: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """The CLI has one ID per effort. The UI has one model plus a separate effort."""
    models = {}
    for slug, label in rows:
        if not slug.startswith("gemini-"):
            continue
        base, _, level = slug.rpartition("-")
        if level not in _EFFORTS:
            base, level = slug, ""
        elif label.lower().endswith(f" ({level})"):
            label = label.rsplit(" (", 1)[0]
        item = models.setdefault(
            base,
            {
                "name": base,
                "label": label or base,
                "engine": "gemini",
                "context_length": context_length_for(base),
                "efforts": [],
                "supports_tools": True,
                "supports_vision": True,
            },
        )
        if level and level not in item["efforts"]:
            item["efforts"].append(level)
            item["efforts"].sort(key=_EFFORTS.index)
    return list(models.values())


async def list_models(refresh: bool = False) -> list[dict[str, Any]]:
    global _cache, _expires
    if not available():
        return []
    async with _lock:
        if refresh or _cache is None or time.monotonic() >= _expires:
            try:
                async with _run("models") as (proc, _):
                    data, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
                    if proc.returncode:
                        raise RuntimeError("agy models failed")
                rows = [line.strip().split(maxsplit=1) for line in data.decode().splitlines()]
                _cache = _catalog([(row[0], row[-1]) for row in rows if row])
                _expires = time.monotonic() + 300
            except (OSError, RuntimeError, asyncio.TimeoutError):
                log.warning("agy models failed, using the last Gemini catalog")
                if _cache is None:
                    _cache = _catalog(
                        [
                            (f"{slug}-{level}" if level else slug, label)
                            for slug, (label, levels) in _FALLBACK.items()
                            for level in levels or ("",)
                        ]
                    )
                _expires = time.monotonic() + 30
        if GEMINI_MODELS:
            by_name = {m["name"]: m for m in _cache}
            return [by_name[n] for n in GEMINI_MODELS if n in by_name]
        return _cache


def _select(model: str, effort: str | None, session: dict) -> str:
    """Validate against this session, including after a model is removed from the account."""
    ids = [m["modelId"] for m in session["models"]["availableModels"] if m["modelId"].startswith("gemini-")]
    if model in ids:
        return model
    for level in (effort, "medium", *_EFFORTS):
        if level in _EFFORTS and f"{model}-{level}" in ids:
            return f"{model}-{level}"
    raise RuntimeError(f"此帳號無法使用 Gemini 模型 {model}，請重新整理模型清單。")


def _permission(params: dict, webui: bool) -> dict:
    call = params.get("toolCall") or {}
    args = call.get("rawInput") or call.get("args") or {}
    allow = (
        webui
        and call.get("name") == "call_mcp_tool"
        and isinstance(args, dict)
        and args.get("ServerName") == "webui"
    )
    kind = "allow_once" if allow else "reject_once"
    for option in params.get("options", []):
        if option.get("kind") == kind:
            return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


class _ACP:
    def __init__(self, proc: asyncio.subprocess.Process, webui: bool):
        self.proc = proc
        self.webui = webui
        self.seq = 0
        self.result: dict = {}

    async def send(self, **payload: Any) -> None:
        line = json.dumps({"jsonrpc": "2.0", **payload}, ensure_ascii=False)
        self.proc.stdin.write((line + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, **params: Any) -> AsyncIterator[dict]:
        """One outstanding client request. The server can ask for permissions mid-turn."""
        self.seq += 1
        await self.send(id=self.seq, method=method, params=params)
        timeout = max(GEMINI_TIMEOUT, 1200) if self.webui and method == "session/prompt" else GEMINI_TIMEOUT
        while True:
            line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
            if not line:
                raise RuntimeError("agy 提早結束，請檢查 agy login 與 CLI 版本。")
            msg = json.loads(line)
            if "method" in msg:
                body = msg.get("params") or {}
                if msg["method"] == "session/update":
                    yield body["update"]
                elif msg["method"] == "session/request_permission":
                    await self.send(id=msg["id"], result=_permission(body, self.webui))
                elif "id" in msg:
                    await self.send(id=msg["id"], error={"code": -32601, "message": "Method not found"})
            elif msg.get("id") == self.seq:
                if err := msg.get("error"):
                    if err.get("code") == -32000:
                        raise RuntimeError("Gemini 登入失效，請在主機執行 agy login。")
                    raise RuntimeError(err.get("message") or "agy ACP error")
                self.result = msg.get("result") or {}
                return

    async def call(self, method: str, **params: Any) -> dict:
        """Setup requests only need the final response."""
        async for _ in self.request(method, **params):
            pass
        return self.result

    async def setup(self, cwd: Path, model: str, effort: str | None, system: str, url: str | None) -> str:
        await self.call("initialize", protocolVersion=1, clientCapabilities={})
        servers = [{"type": "http", "name": "webui", "url": url, "headers": []}] if url else []
        meta = {"antigravity": {"systemPrompt": {"append": system}}}
        session = await self.call("session/new", cwd=str(cwd), mcpServers=servers, _meta=meta)
        sid = session["sessionId"]
        selected = _select(model, effort, session)
        await self.call("session/set_model", sessionId=sid, modelId=selected)
        return sid


async def chat_stream(
    model: str,
    messages: list[dict[str, Any]],
    system: str,
    think: bool = False,
    effort: str | None = None,
    mcp_url: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    text, images = build_prompt(messages, "")
    prompt = [{"type": "text", "text": "User message:\n" + text}]
    for image in images:
        b64 = image.split(",", 1)[-1] if image.startswith("data:") else image
        prompt.append({"type": "image", "mimeType": guess_media_type(b64), "data": b64})
    tools = "Only use tools from the webui MCP server." if mcp_url else "Do not call any tools."
    system += (
        f"\nRespond directly in this chat. {tools}"
        " Do not use terminal, filesystem, browser, agents or built-in image generation."
        " Do not create files or artifacts."
    )
    try:
        async with _run(
            "acp", "--sandbox", "--disable-telemetry", "--include-default-customizations=false"
        ) as (proc, work):
            acp = _ACP(proc, bool(mcp_url))
            sid = await acp.setup(work, model, effort, system, mcp_url)
            produced = False
            async for update in acp.request("session/prompt", sessionId=sid, prompt=prompt):
                kind = update.get("sessionUpdate")
                if kind == "usage_update" and update.get("used"):
                    yield {"type": "usage", "prompt_tokens": update["used"], "num_ctx": update.get("size")}
                if kind == "agent_message_chunk" or (kind == "agent_thought_chunk" and think):
                    delta = (update.get("content") or {}).get("text")
                    if delta:
                        produced |= kind == "agent_message_chunk"
                        yield {
                            "type": "text" if kind == "agent_message_chunk" else "thinking",
                            "delta": delta,
                        }
            stop = acp.result.get("stopReason")
            if stop != "end_turn" or not produced:
                raise RuntimeError(f"Gemini 未完成回覆（{stop or 'empty'}）")
    except asyncio.TimeoutError:
        yield {"type": "error", "message": "Gemini 回覆逾時"}
    except Exception as exc:
        message = re.sub(r"/mcp/session/[^\s\"']+", "/mcp/session/…", str(exc))
        yield {"type": "error", "message": f"Gemini CLI：{message[:500]}"}


async def chat_once(
    model: str, messages: list[dict[str, Any]], system: str, *, effort: str | None = None
) -> str:
    chunks = []
    async for ev in chat_stream(model, messages, system, effort=effort):
        if ev["type"] == "error":
            raise RuntimeError(ev["message"])
        if ev["type"] == "text":
            chunks.append(ev["delta"])
    return "".join(chunks).strip()
