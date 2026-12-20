"""Ollama 串接：列模型、查能力、串流聊天。"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import time
from typing import Any, AsyncIterator

import httpx

import settings_store
from config import HTTP_TIMEOUT

log = logging.getLogger(__name__)

# 一次請求裡發生、使用者應該知道的事（例如思考模式沒給出答案而自動改用不思考）。
# 入口（分鏡、圖片說故事、壓縮摘要）先呼叫 start_notices() 拿到清單，chat_once 往裡面塞，
# 入口最後把清單放進回應的 notices 給前端顯示。用 ContextVar 所以不用一路傳參數；
# asyncio.gather 起的子任務會複製 context，拿到的是同一個 list 物件，照樣寫得進去。
_notices: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "ollama_notices", default=None
)


def start_notices() -> list[dict[str, Any]]:
    """開始收集這次請求的提醒；回傳的 list 會被 chat_once 就地附加。"""
    lst: list[dict[str, Any]] = []
    _notices.set(lst)
    return lst


def _notice(code: str, **detail: Any) -> None:
    lst = _notices.get()
    if lst is not None and not any(n.get("code") == code for n in lst):
        lst.append({"code": code, **detail})

# /api/show 快取：{model: {"caps": [...], "ctx": int|None}}
_show_cache: dict[str, dict[str, Any]] = {}


def clear_caps_cache() -> None:
    """來源變更時呼叫，清掉快取。"""
    _show_cache.clear()



def _raise_for_ollama(resp: httpx.Response) -> None:
    """非 2xx 時把 Ollama 回的 error 文字（模型不存在、記憶體不足…）帶進例外，
    不然 raise_for_status 只會給一串 URL。"""
    if resp.status_code < 400:
        return
    try:
        msg = (resp.json() or {}).get("error") or ""
    except ValueError:
        msg = resp.text[:300]
    raise RuntimeError(f"Ollama 回應 {resp.status_code}" + (f"：{msg}" if msg else ""))

async def list_models(refresh: bool = False) -> list[dict[str, Any]]:
    """回傳模型清單，附帶 supports_tools/thinking/vision 與 context_length。

    refresh：先清掉 /api/show 快取（ollama create 覆蓋同名模型後，能力可能變了）。"""
    if refresh:
        clear_caps_cache()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{settings_store.get_ollama_url()}/api/tags")
        resp.raise_for_status()
        models = resp.json().get("models", [])

        # 每個模型的 /api/show 同時問（上限 8 個）：模型多時（上百個）一個一個問，剛啟動的第一次要等好幾秒
        gate = asyncio.Semaphore(8)

        async def one(m: dict[str, Any]) -> dict[str, Any]:
            name = m["name"]
            async with gate:
                info = await _show(client, name)
            caps = info["caps"]
            return {
                "name": name,
                "size": m.get("size"),
                "family": m.get("details", {}).get("family"),
                "supports_tools": "tools" in caps,
                "supports_thinking": "thinking" in caps,
                "supports_vision": "vision" in caps,
                "context_length": info["ctx"],
                # 能選的推理強度（Ollama 回報的，否則從 template 判斷，見 _show）；[]＝只有思考開 / 關。設定頁的下拉用
                "efforts": info["levels"],
                "effort_default": info["level_default"],
            }

        return list(await asyncio.gather(*(one(m) for m in models)))


async def ping() -> bool:
    """Ollama 連得上嗎：只問版本（健康檢查用，不必為了這個抓整份模型清單）。5 秒沒回當連不上。"""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{settings_store.get_ollama_url()}/api/version")
            return resp.status_code == 200
    except Exception:  # noqa: BLE001
        return False


# 推理強度：Ollama 的 think 只接受 true / false 和這幾個字串，字串原樣交給模型 template
# （Jinja template 的 reasoning_effort，gpt-oss 這類 Go template 的 ThinkLevel）。
# template 不認得的值會讓 Ollama 回 500，所以每個模型能選哪些要看它的 template。
API_THINK_LEVELS = ("low", "medium", "high", "max")
_LEVEL_ORDER = ("low", "medium", "high", "xhigh", "max")
_EFFORT_CHECK = re.compile(r"reasoning_effort[^\n]*?not in \(([^)]*)\)")
_EFFORT_DEFAULT = re.compile(
    r"reasoning_effort\s*\|\s*default\(\s*['\"](\w+)['\"]"
    r"|reasoning_effort\s+if\s+reasoning_effort\s+is\s+not\s+none\s+else\s+['\"](\w+)['\"]"
)


def think_levels(template: str) -> tuple[list[str], str | None]:
    """從 template 看出這個模型能選的推理強度 → (等級，由低到高；開思考但不指定等級時的預設)。

    - Go template 用 ThinkLevel（gpt-oss）：low / medium / high，預設 medium。
    - Jinja template 檢查 reasoning_effort（例如 qwen3.8 接受 low / medium / xhigh、預設 xhigh；
      qwen4 接受 low / high / xhigh / off、預設 high）：能選的＝template 接受的 ∩ Ollama 接受的，
      再加上 template 的預設（qwen3.8 的 xhigh 只能這樣用到：送 think=true 讓 template 用預設）。
      off 不列，關思考用「顯示思考過程」開關。
    - 其他：[]，只有開 / 關。"""
    if not template:
        return [], None
    if "{%" not in template:
        return (["low", "medium", "high"], "medium") if "ThinkLevel" in template else ([], None)
    m = _EFFORT_CHECK.search(template)
    if not m:
        return [], None
    accepted = set(re.findall(r"['\"](\w+)['\"]", m.group(1)))
    d = _EFFORT_DEFAULT.search(template)
    default = (d.group(1) or d.group(2)) if d else None
    if default not in accepted:
        default = None
    levels = [lv for lv in _LEVEL_ORDER if lv in accepted and (lv in API_THINK_LEVELS or lv == default)]
    return levels, default


def reported_think_levels(thinking: Any) -> tuple[list[str], str | None]:
    """Ollama 自己回報的推理強度（/api/show 的 thinking：{"values": [...], "default": ...}）
    → (等級，由低到高；預設)。用 Ollama 內建 renderer 的模型（例如 Muse Glimmer 1.5：
    low / medium / high / xhigh，預設 xhigh）才有；這種模型的 template 只有 {{ .Prompt }}，
    從 template 看不出等級。values 裡的 false 是「關閉思考」，不算等級。沒回報 → ([], None)。"""
    if not isinstance(thinking, dict):
        return [], None
    values = [v for v in thinking.get("values") or [] if isinstance(v, str) and v]
    levels = [lv for lv in _LEVEL_ORDER if lv in values] + [v for v in values if v not in _LEVEL_ORDER]
    default = thinking.get("default")
    return levels, default if default in levels else None


def think_value(
    levels: list[str], effort: str | None, sendable: tuple[str, ...] | list[str] = API_THINK_LEVELS
) -> bool | str:
    """開思考時送給 Ollama 的 think：模型沒有推理強度 → true；有就送等級字串。
    effort 不在模型的清單裡就換成最接近的（一樣近取低的，跟設定頁的顯示一致）；
    Ollama 不收的等級（template 預設的 xhigh）送 true，讓 template 用它的預設。
    sendable：能原樣送給 Ollama 的等級；模型的等級是 Ollama 自己回報的時候，就是那份清單。"""
    if not levels:
        return True
    e = (effort or "").lower()
    if e == "minimal":
        e = "low"
    if e not in levels:
        rank = _LEVEL_ORDER.index(e) if e in _LEVEL_ORDER else _LEVEL_ORDER.index("medium")
        e = min(levels, key=lambda lv: (abs(_LEVEL_ORDER.index(lv) - rank), _LEVEL_ORDER.index(lv)))
    return e if e in sendable else True


_BLOB_FROM = re.compile(r"(?m)^FROM\s+\S*/blobs/(sha256-[0-9a-f]{64})\s*$")


async def model_blobs(model: str) -> list[str]:
    """這個模型的檔案在 Ollama models/blobs 底下的檔名（sha256-…）；問不到回 []。"""
    async with httpx.AsyncClient(timeout=30) as client:
        return (await _show(client, model))["blobs"]


async def model_think_levels(model: str) -> list[str]:
    """這個模型能選的推理強度（見 think_levels）；問不到回 []。"""
    async with httpx.AsyncClient(timeout=30) as client:
        return (await _show(client, model))["levels"]


async def model_think_value(model: str, effort: str | None) -> bool | str:
    """開思考時要送給這個模型的 think（見 think_value）。"""
    async with httpx.AsyncClient(timeout=30) as client:
        info = await _show(client, model)
    return think_value(info["levels"], effort, info["sendable"])


async def _show(client: httpx.AsyncClient, model: str) -> dict[str, Any]:
    if model in _show_cache:
        return _show_cache[model]
    info = {"caps": [], "ctx": None, "levels": [], "level_default": None,
            "sendable": API_THINK_LEVELS, "blobs": []}
    try:
        resp = await client.post(
            f"{settings_store.get_ollama_url()}/api/show",
            json={"model": model},
            timeout=30,
        )
        resp.raise_for_status()
        d = resp.json()
        info["caps"] = d.get("capabilities", []) or []
        # Modelfile 的 FROM …/blobs/sha256-…：這個模型的檔案（模型本體、投影器），查表預讀用
        info["blobs"] = _BLOB_FROM.findall(d.get("modelfile") or "")
        if "thinking" in info["caps"]:
            # Ollama 自己回報的等級優先（內建 renderer 的模型）；沒有才從 template 判斷
            info["levels"], info["level_default"] = reported_think_levels(d.get("thinking"))
            if info["levels"]:
                info["sendable"] = tuple(info["levels"])
            else:
                info["levels"], info["level_default"] = think_levels(d.get("template") or "")
        mi = d.get("model_info", {}) or {}
        for k, v in mi.items():
            if k.endswith("context_length"):
                info["ctx"] = v
                break
    except Exception:
        pass
    _show_cache[model] = info
    return info


async def model_supports_tools(model: str) -> bool:
    async with httpx.AsyncClient(timeout=30) as client:
        return "tools" in (await _show(client, model))["caps"]


async def model_supports_vision(model: str) -> bool:
    async with httpx.AsyncClient(timeout=30) as client:
        return "vision" in (await _show(client, model))["caps"]


async def chat_stream(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    think: bool | None = None,
    num_ctx: int | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """串流呼叫 ollama /api/chat，逐塊 yield 解析後的 JSON。

    每塊形如 {"message": {...}, "done": bool, "prompt_eval_count": int, ...}
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    if tools:
        payload["tools"] = tools
    if think is not None:
        payload["think"] = think
    if num_ctx:
        payload["options"] = {"num_ctx": int(num_ctx)}

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        async with client.stream(
            "POST", f"{settings_store.get_ollama_url()}/api/chat", json=payload
        ) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                _raise_for_ollama(resp)
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


# 思考的 token 上限：思考型模型偶爾會在思考裡打轉，超過就停下來、關掉思考重來（chat_once）
THINK_TOKEN_LIMIT = 8000


async def _stream_chat(client: httpx.AsyncClient, url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """用串流收下整段回覆，組成跟非串流一樣的結果。逾時只算「多久沒收到資料」（client 的
    read timeout），所以生成得久但一直有輸出時不會因為總時間超過 HTTP_TIMEOUT 而失敗。
    思考超過 THINK_TOKEN_LIMIT 就中斷連線（Ollama 會停止生成），回 done_reason="think_limit"。"""
    for _ in range(2):
        body = {**payload, "stream": True}
        async with client.stream("POST", url, json=body) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                if resp.status_code == 400 and "think" in payload and "think" in resp.text.lower():
                    payload.pop("think")  # 此模型不允許切換思考
                    continue
                _raise_for_ollama(resp)
            thinking: list[str] = []
            content: list[str] = []
            last: dict[str, Any] = {}
            think_tokens = 0
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama：{chunk['error']}")
                msg = chunk.get("message") or {}
                if msg.get("thinking"):
                    thinking.append(msg["thinking"])
                    think_tokens += 1
                    if body.get("think") and think_tokens > THINK_TOKEN_LIMIT:
                        last = {"done_reason": "think_limit", "eval_count": think_tokens}
                        break
                if msg.get("content"):
                    content.append(msg["content"])
                if chunk.get("done"):
                    last = chunk
                    break
            return {**last, "message": {"role": "assistant", "thinking": "".join(thinking),
                                        "content": "".join(content)}}
    raise RuntimeError("Ollama 拒絕了這個請求")


async def chat_once(
    model: str,
    messages: list[dict[str, Any]],
    num_ctx: int | None = None,
    think: bool | None = None,
) -> str:
    """一次拿到完整回覆（分鏡 / 圖片說故事 / compact 摘要用；內部用串流收，見 _stream_chat）。

    think：True/False 明確開關思考（只對有 thinking 能力的模型送出），None＝交給模型預設。
    思考型模型有時會在思考裡打轉直到額度用完、沒走到最終答案（content 空字串），
    或思考把 num_ctx 吃掉大半、最終答案寫到一半被截斷（done_reason=length）；
    這兩種情況若還沒關思考，就自動關掉再試一次。有完整的最終答案時一律用最終答案。"""
    payload: dict[str, Any] = {"model": model, "messages": messages, "stream": False}
    if num_ctx:
        payload["options"] = {"num_ctx": int(num_ctx)}
    url = f"{settings_store.get_ollama_url()}/api/chat"
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        can_think = "thinking" in (await _show(client, model))["caps"]
        if can_think and think is not None:
            payload["think"] = bool(think)

        async def call() -> dict[str, Any]:
            data = await _stream_chat(client, url, payload)
            msg = data.get("message") or {}
            # done_reason=length 代表輸出被截斷（超出 num_ctx / num_predict），JSON 類回覆會因此壞掉
            (log.warning if data.get("done_reason") == "length" else log.info)(
                "chat_once %s think=%s done_reason=%s prompt_eval=%s eval=%s thinking=%d content=%d",
                model, payload.get("think"), data.get("done_reason"), data.get("prompt_eval_count"),
                data.get("eval_count"), len(msg.get("thinking") or ""), len(msg.get("content") or ""),
            )
            return data

        data = await call()
        content = ((data.get("message") or {}).get("content") or "").strip()
        # 沒有最終內容、輸出被截斷（思考把 num_ctx 吃完）或思考超過上限，且思考還沒關：關掉思考重來一次
        reason = {"length": "truncated", "think_limit": "long"}.get(data.get("done_reason") or "")
        if (not content or reason) and can_think and payload.get("think") is not False:
            reason = reason or "empty"
            log.warning("chat_once %s: %s while thinking; retrying with think=false", model, reason)
            _notice("think_fallback", reason=reason, model=model)
            payload["think"] = False
            data = await call()
            content = ((data.get("message") or {}).get("content") or "").strip()
        if not content:
            raise RuntimeError(
                "模型沒有回傳最終內容（done_reason=%s）。可能整段輸出都在思考或被截斷，"
                "請關閉思考、換個模型或縮短提示再試。" % data.get("done_reason")
            )
        return content


async def _loaded(client: httpx.AsyncClient, model: str) -> dict[str, Any] | None:
    """/api/ps 裡這個模型的項目（沒載入回傳 None）。"""
    resp = await client.get(f"{settings_store.get_ollama_url()}/api/ps")
    _raise_for_ollama(resp)
    for m in resp.json().get("models", []) or []:
        if model in (m.get("name"), m.get("model")):
            return m
    return None


async def reload_model(model: str, num_ctx: int | None = None) -> dict[str, Any]:
    """把模型從記憶體卸載再重新載入。

    載入時帶跟聊天一樣的 num_ctx，不然第一次聊天 Ollama 會因 context 不同再重載一次。
    卸載請求會馬上回應、實際卸載在背景進行，所以先等它從 /api/ps 消失再載入，
    否則載入請求可能直接沿用還沒卸掉的舊 runner。"""
    base = settings_store.get_ollama_url()
    started = time.monotonic()
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        was_loaded = await _loaded(client, model) is not None
        if was_loaded:
            resp = await client.post(f"{base}/api/generate", json={"model": model, "keep_alive": 0})
            _raise_for_ollama(resp)
            for _ in range(120):  # 最多等 60 秒
                if await _loaded(client, model) is None:
                    break
                await asyncio.sleep(0.5)
            else:
                raise RuntimeError("模型卸載逾時（60 秒內仍在記憶體中）")

        payload: dict[str, Any] = {"model": model}
        if num_ctx:
            payload["options"] = {"num_ctx": int(num_ctx)}
        # 不帶 prompt 的 /api/generate 只載入模型（回應沒有 load_duration，所以自己計時）
        resp = await client.post(f"{base}/api/generate", json=payload)
        _raise_for_ollama(resp)
        ps = await _loaded(client, model) or {}
    seconds = round(time.monotonic() - started, 1)
    log.info("reload_model %s num_ctx=%s was_loaded=%s %.1fs vram=%s",
             model, num_ctx, was_loaded, seconds, ps.get("size_vram"))
    return {
        "model": model,
        "was_loaded": was_loaded,
        "seconds": seconds,
        "size": ps.get("size"),
        "size_vram": ps.get("size_vram"),
        "context_length": ps.get("context_length"),
    }
