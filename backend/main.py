"""FastAPI 主程式：REST 代理 + SSE 聊天 + 圖片服務 + 儲存位置設定。"""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

import threading

import logging

from errors import describe
import a1111_client
import booru_characters
import chat as chat_mod
import chat_runs
from cli_clients import CLI_CLIENTS
import comic as comic_mod
import comics_store
import config
import conversations_store
import docker_probe
import image_library
import langgraph_exec
import langgraph_history
import langgraph_store
import mcp_client
import tool_gateway
import lora_refs
import loras
import ollama_client
import ollama_warm
import prompt_history_store
import settings_store
import skills_store
import story as story_mod
import strata_client
import web_tools
from config import BROWSE_ROOTS, CORS_ORIGINS, DEFAULT_IMAGE_SETTINGS

# uvicorn 只幫自己的 logger 接 handler；這裡把 root 接上，comic / story / ollama_client 的
# INFO（每次 chat_once 的 done_reason、token 數）與 WARNING（非 JSON 回覆）才會出現在 docker logs
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("webui")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await ollama_warm.manager.start()
    try:
        yield
    finally:
        await ollama_warm.manager.close()


app = FastAPI(title="Chat + Ollama + A1111 WebUI", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 載入持久化設定（圖片儲存目錄等）+ 初始化對話資料庫
settings_store.load()
conversations_store.init()
comics_store.init()
# 背景補齊角色關鍵字（向 danbooru 抓人氣角色；失敗則只用內建清單，不阻塞啟動）
threading.Thread(target=booru_characters.ensure_enriched, daemon=True).start()


@app.get("/api/civitai-cache/{name}")
async def serve_civitai_thumb(name: str):
    """civitai 搜尋卡片的範例圖縮圖（由 civitai_cards 暫存在 DATA_DIR/civitai-cache）。"""
    import civitai_cards

    fp = civitai_cards.cache_path(name)
    if not fp:
        raise HTTPException(404, "找不到縮圖")
    return FileResponse(fp)


@app.get("/images/{filename}")
async def serve_image(filename: str):
    """從目前（與歷來）儲存目錄動態服務生成圖片。"""
    fp = settings_store.find_image(filename)
    if not fp:
        raise HTTPException(404, "找不到圖片")
    return FileResponse(fp)


class AgentConfig(BaseModel):
    enabled: bool = False
    engine: Literal["ollama", "strata", "codex", "gemini", "claude_cli"] | None = None
    model: str = ""
    web: bool = False
    parallel: int = Field(default=2, ge=1, le=4)


class ChatRequest(BaseModel):
    agent_config: AgentConfig | None = None
    model: str
    messages: list[dict[str, Any]]
    tools_enabled: bool = True
    image_settings: dict[str, Any] | None = None
    think: bool | None = None
    web_enabled: bool = False
    num_ctx: int | None = None
    # 本回合附件的「原始」圖片位元組（未經前端縮圖/轉檔），僅供 read_png_info 讀 metadata。
    image_sources: list[str] | None = None
    # AI 引擎：ollama | claude_cli | codex | gemini | strata
    engine: str = "ollama"
    # 推理強度依引擎與模型而定
    effort: str | None = None
    # 啟用的技能 slug（Agent Skill）；空＝不啟用
    skill: str | None = None
    # 這則回覆屬於哪個對話的哪則訊息（前端先存好）。有帶就在後端跑完，不跟著連線斷
    conversation_id: str | None = None
    message_id: str | None = None


@app.get("/api/health")
async def health() -> dict[str, Any]:
    # 兩邊同時問；Ollama 只問版本（不抓模型清單），其中一邊慢不會拖到另一邊
    # A1111 的功能都走 MCP：連得上 Forge 的 /mcp、token 也對才算連線
    ollama_ok, a1111 = await asyncio.gather(
        ollama_client.ping(), mcp_client.check("a1111", settings_store.get_a1111_url())
    )
    out: dict[str, Any] = {"ollama": ollama_ok, "a1111": a1111["ok"]}
    if not a1111["ok"]:
        out["a1111_detail"] = a1111["detail"]
    return out


@app.get("/api/models")
async def models(engine: str = "ollama", refresh: bool = False) -> list[dict[str, Any]]:
    if engine == "gemini":
        return await CLI_CLIENTS[engine].list_models(refresh=refresh)
    if engine in CLI_CLIENTS:
        return CLI_CLIENTS[engine].list_models()
    if engine == "strata":
        try:
            return await strata_client.list_models()
        except Exception as e:
            raise HTTPException(502, f"無法連線 Strata：{describe(e)}")
    try:
        return await ollama_client.list_models(refresh=refresh)
    except Exception as e:
        raise HTTPException(502, f"無法連線 Ollama：{describe(e)}")


class OllamaSelection(BaseModel):
    previous: str = ""
    current: str = ""


@app.post("/api/ollama/selection")
async def ollama_selection(req: OllamaSelection) -> dict[str, bool]:
    ollama_warm.manager.switch(req.previous, req.current)
    return {"ok": True}


@app.get("/api/ollama/lookup")
async def ollama_lookup() -> dict[str, Any]:
    return ollama_warm.manager.status()


class OllamaReloadRequest(BaseModel):
    model: str
    # 跟聊天送的 num_ctx 一樣，載入後第一次聊天才不會再重載
    num_ctx: int | None = None


@app.post("/api/ollama/reload")
async def ollama_reload(req: OllamaReloadRequest) -> dict[str, Any]:
    """把 Ollama 模型從記憶體卸載後重新載入。"""
    try:
        with ollama_warm.manager.reloading(req.model):
            return await ollama_client.reload_model(req.model, req.num_ctx)
    except Exception as e:
        # 前綴「重新載入失敗」由前端依語言加上
        raise HTTPException(502, describe(e))


@app.get("/api/engines")
async def engines() -> dict[str, Any]:
    """回報哪些 AI 引擎可用（給前端啟用/停用選項）。"""
    return {
        "ollama": True,
        **{name: client.available() for name, client in CLI_CLIENTS.items()},
        # 連得上、API key 對、模型已載入（結果快取幾秒）
        "strata": await strata_client.available(),
    }


@app.get("/api/sd-models")
async def sd_models() -> list[dict[str, str]]:
    try:
        return await a1111_client.list_sd_models()
    except Exception as e:
        raise HTTPException(502, f"無法連線 A1111：{describe(e)}")


@app.get("/api/sd-modules")
async def sd_modules() -> list[dict[str, str]]:
    """Forge 能選的 VAE / 文字編碼器（圖片設定的多選）：[{name, kind: vae | text_encoder}]。"""
    try:
        return await a1111_client.list_modules()
    except Exception as e:
        raise HTTPException(502, f"無法連線 A1111：{describe(e)}")


@app.get("/api/samplers")
async def samplers() -> list[str]:
    try:
        return await a1111_client.list_samplers()
    except Exception as e:
        raise HTTPException(502, f"無法連線 A1111：{describe(e)}")


@app.get("/api/defaults")
async def defaults() -> dict[str, Any]:
    """前端初始化用：預設 SD 參數 + A1111 當前載入的 checkpoint。"""
    current = await a1111_client.get_current_model()
    return {
        "image_settings": DEFAULT_IMAGE_SETTINGS,
        "current_sd_model": current,
        "storage": settings_store.info(),
        # 是否有掛載 sd-webui-prompt-history 的資料目錄（決定前端是否顯示「歷史」按鈕）
        "prompt_history": prompt_history_store.available(),
    }


# ---- 圖片儲存位置 ----
@app.get("/api/storage")
def get_storage() -> dict[str, Any]:
    return settings_store.info()


class StorageRequest(BaseModel):
    image_dir: str


def _ensure_allowed(path: Path) -> Path:
    """把路徑限制在 BROWSE_ROOTS 白名單內（預設家目錄與 DATA_DIR，可用環境變數調整）。"""
    try:
        resolved = path.expanduser().resolve()
    except Exception:
        raise HTTPException(400, "無效的路徑")
    if not any(
        resolved == root or resolved.is_relative_to(root) for root in BROWSE_ROOTS
    ):
        raise HTTPException(403, "此路徑不在允許範圍內（可用 BROWSE_ROOTS 環境變數調整）")
    return resolved


@app.put("/api/storage")
def set_storage(req: StorageRequest) -> dict[str, Any]:
    _ensure_allowed(Path(req.image_dir))
    try:
        settings_store.set_image_dir(req.image_dir)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"無法設定此目錄：{e}")
    return settings_store.info()


# ---- 伺服器端資料夾瀏覽（給目錄選擇器用）----
@app.get("/api/browse")
def browse(path: str | None = None) -> dict[str, Any]:
    """列出某目錄下的子資料夾，供前端逐層瀏覽。未給 path 時從家目錄開始。"""
    base = _ensure_allowed(Path(path) if path else Path.home())
    if not base.is_dir():
        raise HTTPException(400, "不是有效的資料夾")

    dirs: list[str] = []
    try:
        for entry in sorted(base.iterdir(), key=lambda e: e.name.lower()):
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    dirs.append(entry.name)
            except (PermissionError, OSError):
                continue
    except PermissionError:
        raise HTTPException(403, "沒有權限存取此資料夾")

    # 上一層若超出白名單就不給（否則前端點「上一層」會 403）
    parent = None
    if base.parent != base and any(
        base.parent == root or base.parent.is_relative_to(root)
        for root in BROWSE_ROOTS
    ):
        parent = str(base.parent)
    return {
        "path": str(base),
        "parent": parent,
        "dirs": dirs,
        "writable": os.access(base, os.W_OK),
    }


class MkdirRequest(BaseModel):
    path: str
    name: str


@app.post("/api/browse/mkdir")
def make_dir(req: MkdirRequest) -> dict[str, Any]:
    name = req.name.strip()
    if not name or "/" in name or name in (".", ".."):
        raise HTTPException(400, "資料夾名稱無效")
    target = _ensure_allowed(Path(req.path)) / name
    try:
        target.mkdir(parents=False, exist_ok=False)
    except FileExistsError:
        raise HTTPException(400, "資料夾已存在")
    except (PermissionError, OSError) as e:
        raise HTTPException(400, f"無法建立資料夾：{e}")
    return {"path": str(target.resolve())}


# ---- 服務來源（Ollama / A1111 / Strata / sd.cpp / MMD 動畫）----
@app.get("/api/sources")
def get_sources() -> dict[str, Any]:
    return settings_store.get_sources()


class SourceCfg(BaseModel):
    mode: str | None = None
    url: str | None = None
    container: str | None = None
    port: int | None = None
    # 只有 Strata 用：不送＝保持原值，空字串＝清除（存在後端，GET /api/sources 不會回傳）
    api_key: str | None = None
    # MCP token（同上：不送＝保持，空字串＝清除）：A1111 的 mcp_token / ch_mcp_token（Civitai Helper），
    # sd.cpp 與 MMD 動畫的 mcp_token
    mcp_token: str | None = None
    ch_mcp_token: str | None = None


class SourcesRequest(BaseModel):
    ollama: SourceCfg | None = None
    a1111: SourceCfg | None = None
    strata: SourceCfg | None = None
    sdcpp: SourceCfg | None = None
    mmd: SourceCfg | None = None


@app.put("/api/sources")
def set_sources(req: SourcesRequest) -> dict[str, Any]:
    changed = []
    try:
        for svc in ("ollama", "a1111", "strata", "sdcpp", "mmd"):
            cfg = getattr(req, svc)
            if cfg is not None:
                settings_store.set_source(svc, cfg.model_dump(exclude_none=True))
                changed.append(svc)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e))
    if "ollama" in changed:
        ollama_client.clear_caps_cache()  # 來源變了，能力快取作廢
    if "strata" in changed:
        strata_client.clear_cache()
    return settings_store.get_sources()


class TestRequest(BaseModel):
    service: str  # "ollama" | "a1111" | "strata" | "sdcpp" | "mmd"
    mode: str = "api"
    url: str | None = None
    container: str | None = None
    port: int | None = None
    # Strata：測試尚未儲存的新 key；不送就用已儲存的（只送到已儲存的網址），空字串＝不帶
    api_key: str | None = None
    # 測試尚未儲存的 MCP token（A1111 / Civitai Helper / sd.cpp / MMD 動畫）；規則同 api_key
    mcp_token: str | None = None
    ch_mcp_token: str | None = None


_TOKEN_WITHHELD = "測試的網址跟已儲存的不同，已儲存的 token / API key 不會送過去（這次沒帶 token）：新網址請重新輸入 token 再測"
_TOKEN_REENTER = "服務網址改過，原本的 token / API key 不會送到新網址（這次沒帶 token）：請重新輸入 token 再存"


def _test_secret(service: str, field: str, url: str, given: str | None) -> tuple[str, str]:
    """「測試連線」要帶的秘密。請求明確帶的照用（空字串＝不帶 token）；沒帶時，已存的秘密（設定頁或 .env）
    只送到這個服務已儲存的網址（scheme + host + port 相同），別的網址一律不帶：秘密不會被送到請求指定的任意網址。
    已儲存的網址也要是可信任網址（settings_store.secret_for）：網址改過、沒重新輸入的 token 不帶。
    回 (要帶的秘密, 沒帶的原因："withheld"＝網址不是已儲存的、"reenter"＝網址改過要重新輸入、""＝沒有要說明的)。"""
    if given is not None:
        return given.strip(), ""
    if settings_store.same_origin(url, settings_store.get_service_url(service)):
        token = settings_store.secret_for(service, field)
        return token, "reenter" if not token and field in settings_store.needs_reentry(service) else ""
    return "", "withheld" if settings_store.has_secret(service, field) else ""


def _note_withheld(res: dict[str, Any], why: str) -> dict[str, Any]:
    """沒帶已存的秘密：結果裡說明（失敗的 detail 開頭就寫，網頁也會另外提示）。"""
    if not why:
        return res
    note = _TOKEN_REENTER if why == "reenter" else _TOKEN_WITHHELD
    res["token_reenter" if why == "reenter" else "token_withheld"] = True
    if not res.get("ok"):
        res["detail"] = f"{note}。{res.get('detail') or ''}"
    ch = res.get("civitai_helper")
    if isinstance(ch, dict) and not ch.get("ok"):
        ch["detail"] = f"{note}。{ch.get('detail') or ''}"
        if res.get("warning"):
            res["warning"] = ch["detail"]
    return res


@app.post("/api/sources/test")
async def test_source(req: TestRequest) -> dict[str, Any]:
    """測試某來源是否連得上（用各服務的健康端點）。"""
    url = settings_store.effective_url(req.model_dump())
    if not url:
        return {"ok": False, "url": url, "detail": "URL 為空"}
    if req.service == "strata":
        key, withheld = _test_secret("strata", "api_key", url, req.api_key)
        return _note_withheld(await _test_strata(url, key), withheld)
    if req.service == "a1111":
        token, w1 = _test_secret("a1111", "mcp_token", url, req.mcp_token)
        ch_token, w2 = _test_secret("a1111", "ch_mcp_token", url, req.ch_mcp_token)
        return _note_withheld(await _test_a1111(url, token, ch_token), w1 or w2)
    if req.service in ("sdcpp", "mmd"):  # 只提供 MCP 伺服器的服務
        token, withheld = _test_secret(req.service, "mcp_token", url, req.mcp_token)
        t0 = time.monotonic()
        res = await mcp_client.check(req.service, url, token)
        if not res["ok"]:
            return _note_withheld({"ok": False, "url": url, "detail": res["detail"]}, withheld)
        return _note_withheld({"ok": True, "url": url, "latency_ms": int((time.monotonic() - t0) * 1000),
                               "tools": res["tools"]}, withheld)
    path = "/api/version"
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            resp = await client.get(f"{url}{path}")
            resp.raise_for_status()
        latency = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "url": url, "latency_ms": latency}
    except Exception as e:
        return {"ok": False, "url": url, "detail": str(e)}


async def _test_a1111(url: str, token: str, ch_token: str) -> dict[str, Any]:
    """A1111 的工具都走 MCP：兩個 MCP 端點（A1111、Civitai Helper）都要連得上、token 要對。
    token 由 _test_secret 決定（空字串＝不帶）。"""
    t0 = time.monotonic()
    a1111 = await mcp_client.check("a1111", url, token)
    ch = await mcp_client.check("civitai-helper", url, ch_token)
    latency = int((time.monotonic() - t0) * 1000)
    if not a1111["ok"]:
        return {"ok": False, "url": url, "detail": a1111["detail"], "civitai_helper": ch}
    out = {"ok": True, "url": url, "latency_ms": latency, "tools": a1111["tools"], "civitai_helper": ch}
    if not ch["ok"]:  # 生圖可以用，Civitai Helper 的功能不行
        out["warning"] = ch["detail"]
    return out


async def _test_strata(url: str, key: str) -> dict[str, Any]:
    """Strata：/v1/models 要帶 API key（由 _test_secret 決定，空字串＝不帶）；順便確認模型已載入。"""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            resp = await client.get(f"{url}/v1/models", headers=headers)
        latency = int((time.monotonic() - t0) * 1000)
        if resp.status_code == 401:
            return {"ok": False, "url": url, "detail": "API key 錯誤或沒有填（HTTP 401）"}
        resp.raise_for_status()
        data = (resp.json() or {}).get("data") or []
        if not data:
            return {"ok": False, "url": url, "detail": "連得上，但 Strata 的模型還沒載入"}
        m = data[0]
        return {"ok": True, "url": url, "latency_ms": latency, "model": m.get("id"),
                "context": (m.get("meta") or {}).get("n_ctx")}
    except Exception as e:
        return {"ok": False, "url": url, "detail": describe(e)}


@app.get("/api/docker/containers")
async def docker_containers() -> dict[str, Any]:
    """列出 docker 容器（best-effort，存取不到 socket 時 available=False）。"""
    try:
        containers = await docker_probe.list_containers()
        return {"available": True, "containers": containers}
    except Exception as e:
        return {"available": False, "reason": str(e), "containers": []}


# ---- Web 搜尋設定 ----
@app.get("/api/web")
def get_web() -> dict[str, Any]:
    return settings_store.get_web()


class WebRequest(BaseModel):
    provider: str | None = None
    searxng_url: str | None = None
    max_results: int | None = None
    fetch_max_chars: int | None = None


@app.put("/api/web")
def set_web(req: WebRequest) -> dict[str, Any]:
    try:
        return settings_store.set_web(req.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/web/test")
async def test_web() -> dict[str, Any]:
    """用目前 provider 試搜一筆，確認可用。"""
    import time as _t

    t0 = _t.monotonic()
    try:
        results = await web_tools.web_search("hello world", max_results=1)
        return {
            "ok": bool(results),
            "count": len(results),
            "latency_ms": int((_t.monotonic() - t0) * 1000),
            "sample": results[0] if results else None,
        }
    except Exception as e:
        return {"ok": False, "detail": str(e)}


class PngInfoRequest(BaseModel):
    image: str  # data URL 或 base64（原圖位元組，metadata 才會在）


@app.post("/api/png-info")
async def png_info(req: PngInfoRequest) -> dict[str, Any]:
    """讀取圖片內嵌的 Stable Diffusion 生成參數（A1111 PNG Info）。"""
    if not req.image:
        raise HTTPException(400, "缺少圖片")
    try:
        return await a1111_client.png_info(req.image)
    except Exception as e:
        raise HTTPException(502, f"讀取 PNG 參數失敗：{describe(e)}")


# ---- 圖片庫（瀏覽、詳細資訊、刪除到垃圾桶 / 還原）----
def _gallery_errors(e: Exception) -> HTTPException:
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e))
    if isinstance(e, PermissionError):
        return HTTPException(403, str(e))
    if isinstance(e, ValueError):
        return HTTPException(400, str(e))
    log.exception("圖片庫失敗")
    return HTTPException(500, describe(e))


@app.get("/api/gallery")
def gallery_list(folder: str = "", q: str = "", kind: str = "", usage: str = "", sort: str = "new",
                 offset: int = 0, limit: int = 60) -> dict[str, Any]:
    try:
        return image_library.list_images(folder or None, q=q, kind=kind, usage=usage, sort=sort,
                                         offset=offset, limit=limit)
    except Exception as e:
        raise _gallery_errors(e)


@app.get("/api/gallery/names")
def gallery_names(folder: str = "", q: str = "", kind: str = "", usage: str = "") -> dict[str, Any]:
    """符合篩選的所有圖（多選「全選符合條件」用）。"""
    try:
        return image_library.list_names(folder or None, q=q, kind=kind, usage=usage)
    except Exception as e:
        raise _gallery_errors(e)


@app.get("/api/gallery/thumb")
def gallery_thumb(name: str, folder: str = "", size: int = 384):
    try:
        fp = image_library.thumb(folder or None, name, size)
    except Exception as e:
        raise _gallery_errors(e)
    # 網址帶了 mtime（?v=），圖改了網址就會變，可以放心快取
    return FileResponse(fp, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@app.get("/api/gallery/info")
def gallery_info(name: str, folder: str = "") -> dict[str, Any]:
    try:
        return image_library.info(folder or None, name)
    except Exception as e:
        raise _gallery_errors(e)


class GalleryDeleteRequest(BaseModel):
    folder: str = ""
    names: list[str]


@app.post("/api/gallery/delete")
def gallery_delete(req: GalleryDeleteRequest) -> dict[str, Any]:
    """移到垃圾桶（可還原）。"""
    try:
        return image_library.delete(req.folder or None, req.names)
    except Exception as e:
        raise _gallery_errors(e)


@app.get("/api/gallery/trash")
def gallery_trash() -> dict[str, Any]:
    return image_library.list_trash()


@app.get("/api/gallery/trash/thumb")
def gallery_trash_thumb(id: str, size: int = 384):
    try:
        fp = image_library.trash_thumb(id, size)
    except Exception as e:
        raise _gallery_errors(e)
    return FileResponse(fp, media_type="image/jpeg")


class GalleryTrashRequest(BaseModel):
    ids: list[str] = []
    all: bool = False


@app.post("/api/gallery/trash/restore")
def gallery_restore(req: GalleryTrashRequest) -> dict[str, Any]:
    try:
        return image_library.restore(req.ids)
    except Exception as e:
        raise _gallery_errors(e)


@app.post("/api/gallery/trash/purge")
def gallery_purge(req: GalleryTrashRequest) -> dict[str, Any]:
    """永久刪除（all＝清空垃圾桶）。"""
    try:
        return image_library.purge(None if req.all else req.ids)
    except Exception as e:
        raise _gallery_errors(e)


# ---- 提示詞歷史（讀取 sd-webui-prompt-history 擴充的紀錄）----
@app.get("/api/prompt-history")
def prompt_history(page: int = 1, q: str = "", page_size: int = 24) -> dict[str, Any]:
    if not prompt_history_store.available():
        raise HTTPException(404, "未設定提示詞歷史目錄（PROMPT_HISTORY_DIR）")
    return prompt_history_store.list_items(page=page, q=q, page_size=page_size)


@app.get("/api/prompt-history/{rec_id}/thumb")
def prompt_history_thumb(rec_id: str, size: int = 256):
    fp = prompt_history_store.thumb_file(rec_id, size)
    if not fp:
        raise HTTPException(404, "找不到縮圖")
    return FileResponse(fp)


def _prompt_history_dir_info() -> dict[str, Any]:
    info = settings_store.prompt_history_info()
    if info["available"]:
        try:
            info["count"] = prompt_history_store.list_items(page=1, page_size=1)["total"]
        except Exception:
            info["count"] = 0
    return info


@app.get("/api/prompt-history-dir")
def prompt_history_dir_get() -> dict[str, Any]:
    return _prompt_history_dir_info()


class PromptHistoryDirRequest(BaseModel):
    dir: str = ""


@app.put("/api/prompt-history-dir")
def prompt_history_dir_set(req: PromptHistoryDirRequest) -> dict[str, Any]:
    try:
        settings_store.set_prompt_history_dir(req.dir)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _prompt_history_dir_info()


# ---- WAI 角色關鍵字搜尋 ----
@app.get("/api/booru-characters")
def booru_characters_search(q: str = "", limit: int = 60) -> list[dict[str, str]]:
    return booru_characters.search(q, max(1, min(200, limit)))


# ---- LoRA 清單 + 觸發詞（讀 A1111 /sdapi/v1/loras） ----
@app.get("/api/loras")
async def loras_search(q: str = "", limit: int = 0) -> list[dict[str, Any]]:
    # limit<=0 → 不限制，回傳全部 LoRA（選單要顯示全部）
    return await loras.search(q, None if limit <= 0 else min(2000, limit))


@app.get("/api/loras/meta-status")
async def lora_meta_status() -> dict[str, Any]:
    """LoRA 內容分類（Civitai 標籤）的背景抓取進度：{total, done, running}。"""
    return loras.meta_status()


@app.post("/api/loras/meta-refresh")
async def lora_meta_refresh() -> dict[str, Any]:
    """「更新分類」：背景重新向 Civitai 查詢全部 LoRA 的分類，回傳進度。"""
    return loras.refresh_categories()


@app.get("/api/loras/examples")
async def lora_examples(name: str) -> dict[str, Any]:
    """LoRA 的 Civitai 範例圖與提示詞（Civitai Helper 提供）。"""
    try:
        return await loras.examples(name)
    except loras.LoraError as e:
        raise HTTPException(e.status, str(e))


class LoraNameRequest(BaseModel):
    name: str


@app.post("/api/loras/refresh-one")
async def lora_refresh_one(req: LoraNameRequest) -> dict[str, Any]:
    """重新讀取一個 LoRA 的 Civitai 資料（來源、分類、作者），回傳更新後的項目。"""
    try:
        return await loras.refresh_one(req.name)
    except loras.LoraError as e:
        raise HTTPException(e.status, str(e))


@app.post("/api/loras/download-examples")
async def lora_download_examples(req: LoraNameRequest) -> dict[str, Any]:
    """把 LoRA 的 Civitai 範例圖全部存到 A1111 的模型旁邊（Civitai Helper），回傳下載統計。"""
    try:
        return await loras.download_examples(req.name)
    except loras.LoraError as e:
        raise HTTPException(e.status, str(e))


@app.post("/api/loras/delete")
async def lora_delete(req: LoraNameRequest) -> dict[str, Any]:
    """永久刪除一個 LoRA 及其相關檔案（透過 Civitai Helper），並重掃清單。"""
    try:
        return await loras.delete(req.name)
    except loras.LoraError as e:
        raise HTTPException(e.status, str(e))


@app.get("/api/loras/references")
async def lora_references() -> dict[str, Any]:
    """漫畫作品裡用到、但目前沒有的 LoRA 名稱（改名 / 刪除後失效的），附建議的替換。"""
    try:
        names, aliases = await loras.names_and_aliases()
    except Exception as e:
        raise HTTPException(502, f"無法取得 LoRA 清單：{describe(e)}")
    return {"missing": lora_refs.missing(names, aliases)}


class LoraReplaceRequest(BaseModel):
    mapping: dict[str, str]  # {舊名: 新名}


@app.post("/api/loras/replace-references")
def lora_replace_references(req: LoraReplaceRequest) -> dict[str, Any]:
    """把漫畫作品裡的 <lora:舊名:…> 換成新名，回傳改到的作品。"""
    return {"projects": lora_refs.replace(req.mapping)}


@app.post("/api/loras/refresh")
async def loras_refresh() -> dict[str, Any]:
    try:
        items = await loras.refresh()
    except Exception as e:
        raise HTTPException(502, f"無法連到 A1111 重新整理 LoRA：{describe(e)}")
    return {"count": len(items), "items": items}


@app.get("/api/a1111-thumb")
async def a1111_thumb(filename: str, size: int = 1024):
    """代理 A1111 的 /sd_extra_networks/thumb（WebUI 模型資料夾裡的圖，例如 Civitai Helper
    存的範例圖 <model>.example_NN.jpeg）。聊天介面無法直接用 A1111 的相對網址，所以由後端轉。
    A1111 自己只允許 extra-networks 目錄內的檔案；這裡再限定副檔名，並縮圖快取。"""
    import hashlib
    import io

    name = (filename or "").strip()
    if not name or not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        raise HTTPException(400, "只支援圖片檔")
    size = max(128, min(2048, size))
    cache_dir = config.DATA_DIR / "a1111_thumbs"
    cache = cache_dir / f"{hashlib.sha1(f'{name}|{size}'.encode()).hexdigest()}.jpg"
    if not cache.is_file():
        raw = await a1111_client.fetch_lora_preview([name])
        if not raw:
            raise HTTPException(404, "A1111 找不到這張圖")
        try:
            from PIL import Image

            cache_dir.mkdir(parents=True, exist_ok=True)
            with Image.open(io.BytesIO(raw)) as im:
                im = im.convert("RGB")
                im.thumbnail((size, size), Image.LANCZOS)
                im.save(cache, "JPEG", quality=85)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"無法解碼圖片：{e}")
    return FileResponse(cache)


@app.get("/api/lora-thumb")
async def lora_thumb(name: str, size: int = 96):
    """LoRA 縮圖（代理 A1111 預覽圖 + Pillow 縮放快取）；無預覽回 404，前端顯示首字母佔位。"""
    fp = await loras.thumb_file(name, max(48, min(512, size)))
    if not fp:
        raise HTTPException(404, "無縮圖")
    return FileResponse(fp)


# ---- 技能（Agent Skills）外掛 ----
@app.get("/api/skills-dir")
def skills_dir_get() -> dict[str, Any]:
    return settings_store.skills_dir_info()


class SkillsDirRequest(BaseModel):
    dir: str = ""


@app.put("/api/skills-dir")
def skills_dir_set(req: SkillsDirRequest) -> dict[str, Any]:
    try:
        return settings_store.set_skills_dir(req.dir)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e))


class SkillScriptsRequest(BaseModel):
    enabled: bool = False


class SkillMaxCharsRequest(BaseModel):
    value: int = 0


@app.put("/api/skills-max-chars")
def skills_max_chars_set(req: SkillMaxCharsRequest) -> dict[str, Any]:
    """技能提示詞注入長度上限（字元）；0＝無上限。回傳與 GET /api/skills-dir 相同的狀態。"""
    try:
        return settings_store.set_skill_max_chars(req.value)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/skills-scripts")
def skills_scripts_set(req: SkillScriptsRequest) -> dict[str, Any]:
    """開關「允許技能執行腳本」（run_skill_script 工具）；回傳與 GET /api/skills-dir 相同的狀態。"""
    return settings_store.set_skill_scripts(req.enabled)


@app.get("/api/skills")
def skills_list() -> list[dict[str, Any]]:
    """列出可用技能（給前端選單）。"""
    return skills_store.list_skills()


@app.get("/api/skills/{slug}")
def skills_get(slug: str) -> dict[str, Any]:
    skill = skills_store.get_skill(slug)
    if not skill:
        raise HTTPException(404, "找不到技能")
    return skill


class SkillSaveRequest(BaseModel):
    slug: str
    content: str  # 完整 SKILL.md 原文


@app.post("/api/skills")
def skills_create(req: SkillSaveRequest) -> dict[str, Any]:
    """新增 / 覆寫技能（在網頁直接編輯 SKILL.md）。"""
    try:
        return skills_store.save_skill(req.slug, req.content)
    except ValueError as e:
        raise HTTPException(400, str(e))


class SkillUpdateRequest(BaseModel):
    content: str


@app.put("/api/skills/{slug}")
def skills_update(slug: str, req: SkillUpdateRequest) -> dict[str, Any]:
    try:
        return skills_store.save_skill(slug, req.content)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/skills/{slug}")
def skills_delete(slug: str) -> dict[str, bool]:
    try:
        ok = skills_store.delete_skill(slug)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ok:
        raise HTTPException(404, "找不到技能")
    return {"ok": True}


@app.post("/api/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    run = None
    if req.conversation_id and req.message_id:
        run = chat_runs.ChatRun(req.conversation_id, req.message_id)
        if req.agent_config and req.agent_config.enabled:
            from chat_agents import AgentPool
            cfg = req.agent_config
            target = (cfg.engine, cfg.model) if cfg.engine and cfg.model else (req.engine, req.model)
            run.agents = AgentPool(run.emit, (req.engine, req.model), target, cfg.parallel,
                                   req.web_enabled and cfg.web, req.num_ctx)
    stream = chat_mod.run_chat(
        control=run,
        model=req.model,
        messages=req.messages,
        tools_enabled=req.tools_enabled,
        image_settings=req.image_settings,
        think=req.think,
        web_enabled=req.web_enabled,
        num_ctx=req.num_ctx,
        image_sources=req.image_sources,
        engine=req.engine,
        effort=req.effort,
        skill=req.skill,
    )
    if req.engine == "ollama":
        stream = ollama_warm.manager.track(req.model, stream)
    if not (req.conversation_id and req.message_id):
        return _chat_stream(stream)  # 舊版前端（分頁還沒重新整理）：跟著連線走
    try:
        run = chat_runs.start(req.conversation_id, req.message_id, stream, run=run)
    except chat_runs.Busy:
        raise HTTPException(409, "這個對話還在回覆中")
    return _chat_stream(chat_runs.follow(run))


def _chat_stream(stream: Any) -> StreamingResponse:
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/chat/runs/{conv_id}")
def chat_run_status(conv_id: str) -> dict[str, Any]:
    """這個對話有沒有回覆正在跑（查不到＝對話裡存的已經是最後結果）。"""
    run = chat_runs.get(conv_id)
    return {"running": bool(run), "message_id": run.msg_id if run else None}


@app.get("/api/chat/runs/{conv_id}/stream")
async def chat_run_stream(conv_id: str) -> StreamingResponse:
    """接上進行中的回覆：先送目前內容（snapshot），再送之後的事件。"""
    run = chat_runs.get(conv_id)
    if not run:
        raise HTTPException(404, "這個對話沒有進行中的回覆")
    return _chat_stream(chat_runs.follow(run, snapshot=True))


class RunInput(BaseModel):
    message_id: str
    text: str = Field(min_length=1, max_length=32000)
    question_id: str | None = None


@app.post("/api/chat/runs/{conv_id}/input")
async def chat_run_input(conv_id: str, req: RunInput) -> dict[str, bool]:
    run = chat_runs.get(conv_id)
    if not run:
        raise HTTPException(409, "這個回覆已結束，請另送新訊息")
    try:
        run.submit(req.message_id, req.text.strip(), req.question_id)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    # Include the user's answer even if the next model step stays quiet for a long time.
    await run.save()
    return {"ok": True}


@app.post("/api/chat/runs/{conv_id}/cancel")
async def chat_run_cancel(conv_id: str, message_id: str | None = None) -> dict[str, bool]:
    """停止回覆（已輸出的部分會留著）。"""
    run = chat_runs.get(conv_id)
    if message_id and run and message_id != run.msg_id:
        raise HTTPException(409, "這個回覆已結束")
    return {"ok": chat_runs.cancel(conv_id)}


class CompactRequest(BaseModel):
    model: str
    messages: list[dict[str, Any]]
    num_ctx: int | None = None
    engine: str = "ollama"
    # Ollama 思考型模型是否先思考（None＝模型預設）
    think: bool | None = None


@app.post("/api/compact")
async def compact(req: CompactRequest) -> dict[str, Any]:
    """把對話濃縮成摘要，讓後續對話省 context。"""
    lines = []
    for m in req.messages:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            who = "User" if role == "user" else "Assistant"
            lines.append(f"{who}: {content}")
    if not lines:
        raise HTTPException(400, "沒有可摘要的內容")

    system = (
        "You compress conversations. Produce a concise but information-dense summary "
        "of the conversation below, preserving all key facts, decisions, names, "
        "numbers, code snippets, file paths and unresolved questions needed to "
        "continue seamlessly. Use the same language as the conversation. "
        "Output only the summary."
    )
    notices = ollama_client.start_notices()
    try:
        if req.engine in CLI_CLIENTS:
            summary = await CLI_CLIENTS[req.engine].chat_once(
                req.model,
                [{"role": "user", "content": "\n\n".join(lines)}],
                system,
            )
        elif req.engine == "strata":
            summary = await strata_client.chat_once(
                req.model,
                [{"role": "user", "content": "\n\n".join(lines)}],
                system,
                think=req.think,
            )
        else:
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": "\n\n".join(lines)},
            ]
            summary = await ollama_client.chat_once(
                req.model, messages, req.num_ctx, think=req.think
            )
    except Exception as e:
        raise HTTPException(502, f"摘要失敗：{describe(e)}")
    return {"summary": summary.strip(), "notices": notices}


# ---- LangGraph 工作流（官方 langgraph.json + Python 專案，每個專案一個 venv）----
def _lg_errors(e: Exception) -> HTTPException:
    if isinstance(e, langgraph_store.NotProject):  # 同名的資料夾不是專案：不刪、不覆寫
        return HTTPException(409, str(e))
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e))
    if isinstance(e, PermissionError):
        return HTTPException(403, str(e))
    if isinstance(e, (ValueError, FileExistsError)):
        return HTTPException(400, str(e))
    log.exception("LangGraph 工作流失敗")
    return HTTPException(502, describe(e))


def _sse_stream(events: Any) -> StreamingResponse:
    """把事件產生器包成 SSE；開始前就失敗（未開啟、沒安裝…）也以 error 事件回報。"""
    async def gen() -> Any:
        try:
            async for ev in events:
                yield chat_mod._sse(ev)
        except Exception as e:
            if not isinstance(e, (ValueError, PermissionError, FileNotFoundError, TimeoutError)):
                log.exception("LangGraph 串流失敗")
            yield chat_mod._sse({"type": "error", "message": describe(e)})

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/langgraph")
def langgraph_overview() -> dict[str, Any]:
    """工作流頁面：是否允許執行、工作流資料夾、專案清單（含 venv 狀態、最近一次執行）。"""
    return {
        "enabled": settings_store.get_langgraph_enabled(),
        "folder": settings_store.langgraph_dir_info(),
        "projects": langgraph_store.list_projects(),
        "templates": langgraph_store.list_templates(),
    }


class LgDirRequest(BaseModel):
    path: str  # 空字串＝回到預設


@app.put("/api/langgraph/dir")
def langgraph_set_dir(req: LgDirRequest) -> dict[str, Any]:
    """換工作流資料夾（要在 BROWSE_ROOTS 裡）；venv 與執行紀錄依資料夾分開存。"""
    if req.path.strip():
        _ensure_allowed(Path(req.path))
    try:
        return settings_store.set_langgraph_dir(req.path)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(400, f"無法使用此資料夾：{e}")


class EnabledRequest(BaseModel):
    enabled: bool


@app.put("/api/langgraph/enabled")
def langgraph_enable(req: EnabledRequest) -> dict[str, bool]:
    return {"enabled": settings_store.set_langgraph_enabled(req.enabled)}


class LgCreateRequest(BaseModel):
    slug: str
    template: str = "example"  # example | empty


@app.post("/api/langgraph/projects")
def langgraph_create(req: LgCreateRequest) -> dict[str, Any]:
    try:
        return langgraph_store.create_project(req.slug.strip(), req.template)
    except Exception as e:
        raise _lg_errors(e)


class LgUploadFile(BaseModel):
    path: str
    b64: str


class LgUploadRequest(BaseModel):
    files: list[LgUploadFile] = []  # 資料夾上傳（相對路徑＋內容）
    zip_b64: str = ""  # 或一個 zip
    replace: bool = False  # 先清掉專案原本的檔案（venv 保留）


@app.post("/api/langgraph/projects/{slug}/upload")
def langgraph_upload(slug: str, req: LgUploadRequest) -> dict[str, Any]:
    try:
        if req.zip_b64:
            return langgraph_store.import_zip(slug, base64.b64decode(req.zip_b64), replace=req.replace)
        files = [(f.path, base64.b64decode(f.b64)) for f in req.files]
        return langgraph_store.import_files(slug, files, replace=req.replace)
    except binascii.Error:
        raise HTTPException(400, "檔案內容不是合法的 base64")
    except Exception as e:
        raise _lg_errors(e)


@app.get("/api/langgraph/projects/{slug}")
def langgraph_project(slug: str) -> dict[str, Any]:
    try:
        return langgraph_store.get_project(slug)
    except Exception as e:
        raise _lg_errors(e)


class LgNameRequest(BaseModel):
    new_slug: str


@app.post("/api/langgraph/projects/{slug}/rename")
def langgraph_rename(slug: str, req: LgNameRequest) -> dict[str, Any]:
    try:
        return langgraph_store.rename_project(slug, req.new_slug)
    except Exception as e:
        raise _lg_errors(e)


@app.post("/api/langgraph/projects/{slug}/duplicate")
def langgraph_duplicate(slug: str, req: LgNameRequest) -> dict[str, Any]:
    try:
        return langgraph_store.duplicate_project(slug, req.new_slug)
    except Exception as e:
        raise _lg_errors(e)


@app.get("/api/langgraph/projects/{slug}/export")
def langgraph_export(slug: str) -> Response:
    """專案打包成 zip 下載（不含 .env、venv、快取）。"""
    try:
        data = langgraph_store.export_zip(slug)
    except Exception as e:
        raise _lg_errors(e)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{slug}.zip"'})


@app.get("/api/langgraph/projects/{slug}/runs")
def langgraph_runs(slug: str) -> list[dict[str, Any]]:
    return langgraph_history.list_runs(slug)


@app.get("/api/langgraph/projects/{slug}/runs/{run_id}")
def langgraph_run_record(slug: str, run_id: str) -> dict[str, Any]:
    try:
        return langgraph_history.get_run(slug, run_id)
    except Exception as e:
        raise _lg_errors(e)


@app.delete("/api/langgraph/projects/{slug}/runs/{run_id}")
def langgraph_run_delete(slug: str, run_id: str) -> dict[str, bool]:
    try:
        langgraph_history.delete_run(slug, run_id)
        return {"ok": True}
    except Exception as e:
        raise _lg_errors(e)


@app.delete("/api/langgraph/projects/{slug}/runs")
def langgraph_runs_clear(slug: str) -> dict[str, int]:
    try:
        return {"deleted": langgraph_history.clear_runs(slug)}
    except Exception as e:
        raise _lg_errors(e)


@app.delete("/api/langgraph/projects/{slug}")
def langgraph_delete(slug: str) -> dict[str, bool]:
    try:
        langgraph_store.delete_project(slug)
        return {"ok": True}
    except Exception as e:
        raise _lg_errors(e)


@app.get("/api/langgraph/projects/{slug}/file")
def langgraph_read_file(slug: str, path: str) -> dict[str, str]:
    try:
        return {"path": path, "content": langgraph_store.read_file(slug, path)}
    except Exception as e:
        raise _lg_errors(e)


class LgFileRequest(BaseModel):
    path: str
    content: str


@app.put("/api/langgraph/projects/{slug}/file")
def langgraph_write_file(slug: str, req: LgFileRequest) -> dict[str, Any]:
    try:
        return langgraph_store.write_file(slug, req.path, req.content)
    except Exception as e:
        raise _lg_errors(e)


@app.delete("/api/langgraph/projects/{slug}/file")
def langgraph_delete_file(slug: str, path: str) -> dict[str, Any]:
    try:
        return langgraph_store.delete_file(slug, path)
    except Exception as e:
        raise _lg_errors(e)


@app.post("/api/langgraph/projects/{slug}/install")
async def langgraph_install(slug: str) -> StreamingResponse:
    """建立 / 更新 venv，安裝紀錄以 SSE 逐行回傳（log），最後 done 或 error。"""
    async def events() -> Any:
        if not settings_store.get_langgraph_enabled():
            raise PermissionError("LangGraph 工作流的執行還沒開啟（工作流頁面上方的開關）")
        async for line in langgraph_store.install(slug):
            yield {"type": "log", "text": line}
        yield {"type": "done", "venv": langgraph_store.venv_status(slug)}

    return _sse_stream(events())


@app.get("/api/langgraph/projects/{slug}/inspect")
async def langgraph_inspect(slug: str) -> dict[str, Any]:
    try:
        return {"graphs": await langgraph_exec.inspect(slug)}
    except Exception as e:
        raise _lg_errors(e)


class LgRunRequest(BaseModel):
    project: str = ""
    graph: str = ""
    target: str = ""  # 聊天 /workflow 的名稱（專案、專案:圖、或唯一的圖 id）；給了就不看 project/graph
    input: Any = None  # JSON 物件，或一段文字（交給執行器對應到輸入欄位）
    engine: str = "ollama"
    model: str = ""
    think: bool | None = None
    effort: str | None = None
    num_ctx: int | None = None
    image_settings: dict[str, Any] | None = None
    recursion_limit: int | None = None
    source: str = "page"  # page | chat（記在執行紀錄）


@app.post("/api/langgraph/run")
async def langgraph_run(req: LgRunRequest) -> StreamingResponse:
    async def events() -> Any:
        project, graph = (
            langgraph_exec.resolve_target(req.target) if req.target else (req.project, req.graph)
        )
        opts = req.model_dump(include={"engine", "model", "think", "effort", "num_ctx",
                                       "image_settings", "recursion_limit", "source"})
        async for ev in langgraph_exec.run(project, graph, req.input, opts):
            yield ev

    return _sse_stream(events())


# ---- MCP 工具閘道（Claude CLI / Codex / Gemini 原生 MCP 連回來；網址每次對話一個，見 tool_gateway）----
@app.api_route("/mcp/session/{token}", methods=["GET", "POST", "DELETE"], include_in_schema=False)
async def mcp_gateway_session(token: str, request: Request) -> Response:
    return await tool_gateway.handle_http(token, request)


@app.middleware("http")
async def _note_local_port(request: Request, call_next: Any) -> Any:
    server = request.scope.get("server")
    if server:
        tool_gateway.note_port(server[1])
    return await call_next(request)


@app.post("/api/langgraph/runs/{run_id}/cancel")
async def langgraph_cancel(run_id: str) -> dict[str, bool]:
    return {"ok": await langgraph_exec.cancel(run_id)}


class LgResumeRequest(BaseModel):
    value: Any = None  # interrupt 的回覆（webui_app.ask 的表單值，或任意 JSON / 文字）


@app.post("/api/langgraph/runs/{run_id}/resume")
async def langgraph_resume(run_id: str, req: LgResumeRequest) -> dict[str, bool]:
    try:
        await langgraph_exec.resume(run_id, req.value)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


# ---- 前端 UI 設定（跨裝置同步；存於 app_settings.json 的 ui blob）----
@app.get("/api/ui-settings")
def get_ui_settings() -> dict[str, Any]:
    return settings_store.get_ui()


@app.put("/api/ui-settings")
def put_ui_settings(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return settings_store.set_ui(body)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---- 對話紀錄（跨裝置、長期保存；存於 SQLite）----
@app.get("/api/conversations")
def list_conversations() -> list[dict[str, Any]]:
    """側欄用的對話摘要清單（不含 messages）。"""
    return [{**c, "running": bool(chat_runs.get(c["id"]))} for c in conversations_store.list_summaries()]


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str) -> dict[str, Any]:
    conv = conversations_store.get(conv_id)
    if not conv:
        raise HTTPException(404, "找不到對話")
    return conv


@app.put("/api/conversations/{conv_id}")
def put_conversation(conv_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """新增或更新整則對話（含 messages）。
    base_updated_at：這份資料以哪個版本為基礎（上次從後端拿到的 updated_at；null＝從沒存過的新對話）。
    伺服器上已經比較新、或對話已在別處刪除 → 409，附目前版本（已刪除是 null），網頁在最新版上重做這次的變更。
    沒帶這個欄位（舊版前端、腳本）照舊整份覆蓋。"""
    body = {**body, "id": conv_id}
    base = body.pop("base_updated_at", conversations_store.ANY)
    if base is not conversations_store.ANY and base is not None and not isinstance(base, (int, float)):
        raise HTTPException(400, "base_updated_at 要是數字或 null")
    try:
        return conversations_store.upsert(body, base)
    except conversations_store.Conflict as e:
        gone = e.current is None
        raise HTTPException(409, {
            "reason": "deleted" if gone else "stale",
            "message": "這則對話已在別處刪除" if gone else "這則對話在別處有更新",
            "current": e.current,
        })
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str) -> dict[str, bool]:
    chat_runs.cancel(conv_id)
    conversations_store.delete(conv_id)
    return {"ok": True}


# ---- 漫畫作品（跨裝置、長期保存；作品存 SQLite，圖片在圖片目錄）----
_COMIC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _check_comic_id(comic_id: str) -> str:
    if not _COMIC_ID_RE.match(comic_id or ""):
        raise HTTPException(400, "作品 id 格式不正確")
    return comic_id


@app.get("/api/comics")
def list_comics() -> list[dict[str, Any]]:
    """作品庫清單（摘要）。"""
    return comics_store.list_summaries()


@app.get("/api/comics/{comic_id}")
def get_comic(comic_id: str) -> dict[str, Any]:
    comic = comics_store.get(_check_comic_id(comic_id))
    if not comic:
        raise HTTPException(404, "找不到作品")
    return comic


@app.put("/api/comics/{comic_id}")
def put_comic(comic_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """新增或更新整份作品（前端自動儲存）。"""
    body = {**body, "id": _check_comic_id(comic_id)}
    try:
        return comics_store.upsert(body)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/comics/{comic_id}")
def delete_comic(comic_id: str) -> dict[str, bool]:
    comics_store.delete(_check_comic_id(comic_id))
    return {"ok": True}


# 分鏡版本：伺服器端不設上限；清單只回摘要，預覽 / 回復才取整份
@app.get("/api/comics/{comic_id}/versions")
def list_comic_versions(comic_id: str) -> list[dict[str, Any]]:
    return comics_store.list_versions(_check_comic_id(comic_id))


@app.post("/api/comics/{comic_id}/versions")
def add_comic_version(comic_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """新增一版（內容相同不重複存，回 duplicate=true）。"""
    _check_comic_id(comic_id)
    if body.get("id") is not None:
        _check_comic_id(str(body["id"]))
    try:
        return comics_store.add_version(comic_id, body)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/comics/{comic_id}/versions/{version_id}")
def get_comic_version(comic_id: str, version_id: str) -> dict[str, Any]:
    v = comics_store.get_version(_check_comic_id(comic_id), _check_comic_id(version_id))
    if not v:
        raise HTTPException(404, "找不到版本")
    return v


@app.delete("/api/comics/{comic_id}/versions/{version_id}")
def delete_comic_version(comic_id: str, version_id: str) -> dict[str, bool]:
    comics_store.delete_version(_check_comic_id(comic_id), _check_comic_id(version_id))
    return {"ok": True}


class ComicPageRequest(BaseModel):
    image: str  # 整頁 PNG 的 data URL 或純 base64


@app.post("/api/comics/{comic_id}/page")
def save_comic_page(comic_id: str, req: ComicPageRequest) -> dict[str, str]:
    """把匯出的整頁 PNG 存進圖片目錄（與生成圖同處、可永久保存），並記到作品上。"""
    _check_comic_id(comic_id)
    b64 = req.image.split(",", 1)[-1] if req.image.startswith("data:") else req.image
    try:
        raw = base64.b64decode(b64, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(400, "圖片不是合法的 base64")
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise HTTPException(400, "只接受 PNG")
    filename = f"comic_{comic_id}_{int(time.time())}.png"
    image_dir = settings_store.get_image_dir()
    image_dir.mkdir(parents=True, exist_ok=True)
    (image_dir / filename).write_bytes(raw)
    url = f"/images/{filename}"
    comic = comics_store.get(comic_id)
    if comic:
        comics_store.upsert({**comic, "pageUrl": url})
    return {"url": url}


class ImageRequest(BaseModel):
    prompt: str
    image_settings: dict[str, Any] | None = None


@app.post("/api/generate-image")
async def generate_image(req: ImageRequest) -> dict[str, Any]:
    """/image 手動後備：直接出圖、跳過 LLM 判斷。"""
    try:
        return await tools_run(req)
    except Exception as e:
        log.exception("圖片生成失敗")
        raise HTTPException(502, f"圖片生成失敗：{describe(e)}")


async def tools_run(req: ImageRequest) -> dict[str, Any]:
    import tools as tools_mod

    kind, kwargs = tools_mod.build_call(
        "generate_image", {"prompt": req.prompt}, req.image_settings, None
    )
    return await a1111_client.txt2img(**kwargs)


# ---- 漫畫分鏡（用 LLM 把劇情拆成多格腳本；出圖仍走 /api/generate-image）----
class StoryboardRequest(BaseModel):
    engine: str = "ollama"
    model: str
    premise: str
    panel_count: int = 6
    # 角色卡：[{name, appearance}]；name 會被引用到每格的 characters
    characters: list[dict[str, Any]] | None = None
    style: str = ""
    lang: str = "zh-TW"
    num_ctx: int | None = None
    # Ollama 思考型模型是否先思考（None＝模型預設；前端有開關）
    think: bool | None = None
    # 使用者自訂的額外指示（指引 AI 分鏡的風格/語氣/內容）
    system: str = ""
    # 覆寫內建的分鏡 system 範本（空＝用預設）
    system_base: str = ""
    # 漫畫選的技能（slug），說明接在分鏡 system 後面
    skills: list[str] = []
    # auto（checkpoint 是 Anima 才寫英文句子）/ tags / sentences
    prompt_mode: str = "auto"
    # 漫畫出圖設定的 checkpoint（空＝Forge 目前選的；auto 用它判斷）
    checkpoint: str = ""
    # 先寫好的故事（/api/comic/story）；有的話依故事切格，每格多一個 beat
    story: str = ""


# ---- 圖片說故事（上傳圖片 → LLM 看圖生成故事或漫畫腳本；與漫畫工作室分開的入口）----
class StoryRequest(BaseModel):
    engine: str = "ollama"
    model: str
    # base64（可含 data URL 前綴）；張數不限，context 夠不夠由前端預估提醒
    images: list[str]
    mode: str = "story"  # story | comic | panels（每張圖一格，補文字）
    lang: str = "zh-TW"
    instructions: str = ""
    length: str = "medium"  # story：short | medium | long
    panel_count: int = 6  # comic
    num_ctx: int | None = None
    think: bool | None = None


@app.post("/api/story/from-image")
async def story_from_image(req: StoryRequest) -> dict[str, Any]:
    try:
        return await story_mod.from_image(
            engine=req.engine,
            model=req.model,
            images=req.images,
            mode=req.mode,
            lang=req.lang,
            instructions=req.instructions,
            length=req.length,
            panel_count=req.panel_count,
            num_ctx=req.num_ctx,
            think=req.think,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("生成失敗")
        raise HTTPException(502, f"生成失敗：{describe(e)}")


@app.get("/api/comic/system-default")
def comic_system_default() -> dict[str, str]:
    """內建分鏡 system 範本，給前端「載入預設」編輯。"""
    return {"system": comic_mod.default_system()}


class PanelPromptRequest(BaseModel):
    engine: str = "ollama"
    model: str
    # 整份分鏡（prompt / expression / characters / dialogue / caption），給模型看前後文
    panels: list[dict[str, Any]]
    index: int  # 要重生的那一格（0 起算）
    premise: str = ""
    characters: list[dict[str, Any]] | None = None
    style: str = ""
    lang: str = "zh-TW"
    instruction: str = ""  # 使用者對這格的要求（選填）
    num_ctx: int | None = None
    think: bool | None = None
    system: str = ""
    # 漫畫選的技能（slug），說明接在分鏡 system 後面
    skills: list[str] = []
    # auto（checkpoint 是 Anima 才寫英文句子）/ tags / sentences
    prompt_mode: str = "auto"
    # 漫畫出圖設定的 checkpoint（空＝Forge 目前選的；auto 用它判斷）
    checkpoint: str = ""
    story: str = ""


@app.post("/api/comic/panel-prompt")
async def comic_panel_prompt(req: PanelPromptRequest) -> dict[str, Any]:
    """只為一格重新產生場景關鍵字與表情。"""
    try:
        return await comic_mod.panel_prompt(
            engine=req.engine,
            model=req.model,
            panels=req.panels,
            index=req.index,
            premise=req.premise,
            characters=req.characters,
            style=req.style,
            lang=req.lang,
            instruction=req.instruction,
            num_ctx=req.num_ctx,
            system=req.system,
            think=req.think,
            skills=req.skills,
            prompt_mode=req.prompt_mode,
            checkpoint=req.checkpoint,
            story=req.story,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("關鍵字生成失敗")
        raise HTTPException(502, f"關鍵字生成失敗：{describe(e)}")


@app.post("/api/comic/storyboard")
async def comic_storyboard(req: StoryboardRequest) -> dict[str, Any]:
    try:
        return await comic_mod.storyboard(
            engine=req.engine,
            model=req.model,
            premise=req.premise,
            panel_count=req.panel_count,
            characters=req.characters,
            style=req.style,
            lang=req.lang,
            num_ctx=req.num_ctx,
            think=req.think,
            system=req.system,
            system_base=req.system_base,
            skills=req.skills,
            prompt_mode=req.prompt_mode,
            checkpoint=req.checkpoint,
            story=req.story,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("分鏡生成失敗")
        raise HTTPException(502, f"分鏡生成失敗：{describe(e)}")


class ComicStoryRequest(BaseModel):
    engine: str = "ollama"
    model: str
    premise: str = ""
    panel_count: int = 6
    characters: list[dict[str, Any]] | None = None
    lang: str = "zh-TW"
    # 額外指示（跟分鏡共用）
    system: str = ""
    # 改寫：目前的故事與修改意見（都空＝寫新的）
    story: str = ""
    instruction: str = ""
    num_ctx: int | None = None
    think: bool | None = None


@app.post("/api/comic/story")
async def comic_story(req: ComicStoryRequest) -> dict[str, Any]:
    """先用劇情大綱、角色卡寫出故事，之後依故事分鏡。"""
    try:
        return await comic_mod.write_story(
            engine=req.engine, model=req.model, premise=req.premise, panel_count=req.panel_count,
            characters=req.characters, lang=req.lang, system=req.system, story=req.story,
            instruction=req.instruction, num_ctx=req.num_ctx, think=req.think,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("故事生成失敗")
        raise HTTPException(502, f"故事生成失敗：{describe(e)}")


class ComicParseRequest(BaseModel):
    engine: str = "ollama"
    model: str
    cards: list[dict[str, Any]]  # [{name, keywords}]
    num_ctx: int | None = None
    think: bool | None = None


@app.post("/api/comic/parse-characters")
async def comic_parse_characters(req: ComicParseRequest) -> dict[str, Any]:
    """角色卡的角色關鍵字（範例 prompt）→ 人物特徵、預設服裝、範例場景。"""
    try:
        return await comic_mod.parse_characters(
            engine=req.engine, model=req.model, cards=req.cards, num_ctx=req.num_ctx, think=req.think,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("角色關鍵字解析失敗")
        raise HTTPException(502, f"角色關鍵字解析失敗：{describe(e)}")


class ComicCheckRequest(BaseModel):
    engine: str = "ollama"
    model: str  # 看圖用的模型（要能看圖）
    panels: list[dict[str, Any]]  # 整份分鏡（beat / prompt / dialogue…），前後格當參考
    index: int
    image: str  # 這格的圖（/images/…）
    story: str = ""
    premise: str = ""
    characters: list[dict[str, Any]] | None = None
    lang: str = "zh-TW"
    num_ctx: int | None = None
    think: bool | None = None


@app.post("/api/comic/check-panel")
async def comic_check_panel(req: ComicCheckRequest) -> dict[str, Any]:
    """出圖後讓視覺模型看圖，確認這格有演對故事；不符合時附重寫關鍵字的建議。"""
    try:
        return await comic_mod.check_panel(
            engine=req.engine, model=req.model, panels=req.panels, index=req.index, image=req.image,
            story=req.story, premise=req.premise, characters=req.characters, lang=req.lang,
            num_ctx=req.num_ctx, think=req.think,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("看圖檢查失敗")
        raise HTTPException(502, f"看圖檢查失敗：{describe(e)}")
