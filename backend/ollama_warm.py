"""Ollama 大型查表的生命週期。

/api/ps 決定哪些模型已經載入，/api/show 的 FROM 決定對應的唯讀 blob。
同一份檔案由所有對話和模型別名共用，僅映射大型 token_embd.weight 張量。
mlock 會把尚未讀取的頁面帶進 RAM。只在背景工作執行緒分批鎖定，
卸載時 munlock 和 munmap。任何一步失敗都讓 Ollama 照常使用其原有的讀取方式。
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import mmap
import os
import re
import struct
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from config import OLLAMA_MODELS_DIR
import settings_store

log = logging.getLogger("webui")

TABLE_SUFFIX = "token_embd.weight"
MIN_TABLE_BYTES = 1 << 30
MEMORY_RESERVE = 2 << 30
CHUNK_BYTES = 8 << 20
POLL_SECONDS = 3
OFFLINE_GRACE = 30

_BLOB_FROM = re.compile(r"(?m)^FROM\s+\S*/blobs/(sha256-[0-9a-f]{64})\s*$")
_GGUF_MAGIC = b"GGUF"
_VALUE_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_INT_FORMATS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 10: "<Q", 11: "<q"}
_TYPE_STRING, _TYPE_ARRAY = 8, 9
_MAX_HEADER = 512 << 20
_MAX_COUNT = 1_000_000


class GGUFError(Exception):
    """模型檔的標頭讀不懂。"""


class _Header:
    """循序讀 GGUF 標頭（有緩衝）；讀超過上限或檔案結尾就報錯。"""

    def __init__(self, handle) -> None:
        self.h = handle
        self.pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > _MAX_HEADER:
            raise GGUFError("GGUF 標頭太大，不像正常的模型檔")
        data = self.h.read(n)
        if len(data) != n:
            raise GGUFError("GGUF 標頭不完整")
        self.pos += n
        return data

    def skip(self, n: int) -> None:
        if n < 0 or self.pos + n > _MAX_HEADER:
            raise GGUFError("GGUF 標頭太大，不像正常的模型檔")
        self.h.seek(n, os.SEEK_CUR)
        self.pos += n

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def string(self) -> bytes:
        return self.take(self.u64())


def read_tables(path: str | os.PathLike) -> dict[str, Any]:
    """GGUF 裡名稱以 token_embd.weight 結尾的張量，和它們在檔案裡的位置。只讀標頭。
    回 {"tables": [{"name", "offset", "size"}], "table_bytes", "file_size"}。"""
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        r = _Header(handle)
        if r.take(4) != _GGUF_MAGIC:
            raise GGUFError("不是 GGUF 檔案")
        version = r.u32()
        if version not in (2, 3):
            raise GGUFError(f"不支援的 GGUF 版本 {version}")
        tensor_count, kv_count = r.u64(), r.u64()
        if tensor_count > _MAX_COUNT or kv_count > _MAX_COUNT:
            raise GGUFError("GGUF 標頭的張量或中繼資料數量不合理")
        alignment = 32
        for _ in range(kv_count):
            key = r.string()
            kind = r.u32()
            if kind == _TYPE_STRING:
                r.skip(r.u64())
            elif kind == _TYPE_ARRAY:
                element, count = r.u32(), r.u64()
                if element == _TYPE_STRING:
                    for _ in range(count):
                        r.skip(r.u64())
                elif element in _VALUE_SIZES:
                    r.skip(count * _VALUE_SIZES[element])
                else:
                    raise GGUFError(f"GGUF 中繼資料的陣列型別 {element} 無法讀取")
            elif kind in _VALUE_SIZES:
                raw = r.take(_VALUE_SIZES[kind])
                if key == b"general.alignment" and kind in _INT_FORMATS:
                    alignment = struct.unpack(_INT_FORMATS[kind], raw)[0]
            else:
                raise GGUFError(f"GGUF 中繼資料的型別 {kind} 無法讀取")
        if not 1 <= alignment <= (1 << 20):
            raise GGUFError(f"GGUF 的 general.alignment 不合理：{alignment}")
        tensors: list[tuple[int, str]] = []
        for _ in range(tensor_count):
            name = r.string().decode("utf-8", "replace")
            dims = r.u32()
            if not 1 <= dims <= 8:
                raise GGUFError(f"張量 {name[:80]} 的維度數 {dims} 不合理")
            r.skip(8 * dims)
            r.u32()  # 型別：長度用位置算，不需要
            tensors.append((r.u64(), name))
        data_offset = -(-r.pos // alignment) * alignment
    data_size = size - data_offset
    if data_size < 0:
        raise GGUFError("GGUF 的資料區在檔案結尾之後")
    tensors.sort()
    tables = []
    for i, (offset, name) in enumerate(tensors):
        end = tensors[i + 1][0] if i + 1 < len(tensors) else data_size
        if offset > data_size or end > data_size or end < offset:
            raise GGUFError(f"張量 {name[:80]} 的位置超出檔案範圍")
        if name.endswith(TABLE_SUFFIX):
            tables.append({"name": name, "offset": data_offset + offset, "size": end - offset})
    return {"tables": tables, "table_bytes": sum(t["size"] for t in tables), "file_size": size}


def merged_ranges(tables: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """查表的 (起點, 長度)，照檔案順序，相連的併成一段。"""
    out: list[list[int]] = []
    for start, length in sorted((t["offset"], t["size"]) for t in tables if t["size"] > 0):
        if out and start <= out[-1][0] + out[-1][1]:
            out[-1][1] = max(out[-1][1], start + length - out[-1][0])
        else:
            out.append([start, length])
    return [(s, n) for s, n in out]


def memory_available() -> int | None:
    """主機可用記憶體和容器剩餘額度取較小值。無法確認時不鎖定。"""
    try:
        with open("/proc/meminfo", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
                    break
            else:
                return None
        for limit, usage in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                             ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
            if Path(limit).is_file():
                maximum = Path(limit).read_text().strip()
                if maximum != "max":
                    available = min(available, int(maximum) - int(Path(usage).read_text()))
                break
        return available
    except (OSError, ValueError, IndexError):
        return None


def _aligned_ranges(tables: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """mmap 的 offset 要對齊，兩段共用一個記憶體頁時只鎖一次。"""
    page = mmap.PAGESIZE
    aligned = []
    for item in tables:
        start, length = item["offset"], item["size"]
        if length:
            first = start // page * page
            end = (start + length + page - 1) // page * page
            aligned.append({"offset": first, "size": end - first})
    return merged_ranges(aligned)


class _LinuxMemory:
    """直接映射唯讀檔案，避免為了取可寫的 buffer 指標而製作私有副本。"""

    def __init__(self) -> None:
        if sys.platform != "linux" or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise OSError("lookup locking requires 64-bit Linux")
        libc = ctypes.CDLL(None, use_errno=True)
        region = [ctypes.c_void_p, ctypes.c_size_t]
        self.mmap = libc.mmap
        self.mmap.argtypes = [*region, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
        self.mmap.restype = ctypes.c_void_p
        self.mlock, self.munlock, self.munmap = libc.mlock, libc.munlock, libc.munmap
        for func in (self.mlock, self.munlock, self.munmap):
            func.argtypes = region
            func.restype = ctypes.c_int

    @staticmethod
    def _error(operation: str) -> OSError:
        code = ctypes.get_errno()
        return OSError(code, f"{operation}: {os.strerror(code)}")

    def map(self, fd: int, offset: int, size: int) -> int:
        addr = self.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, offset)
        if addr == ctypes.c_void_p(-1).value:
            raise self._error("mmap")
        return addr

    def lock(self, address: int, size: int) -> None:
        if self.mlock(address, size):
            raise self._error("mlock")

    def release(self, address: int, size: int) -> None:
        # 即使只鎖了一部分或 munlock 失敗，也要解除整個映射。
        if self.munlock(address, size):
            log.warning("%s", self._error("munlock"))
        if self.munmap(address, size):
            log.error("%s", self._error("munmap"))


def _memlock_limit() -> int | None:
    if sys.platform != "linux":
        return None
    import resource

    limit, _ = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    return None if limit == resource.RLIM_INFINITY else limit


def _check_budget(size: int) -> None:
    limit = _memlock_limit()
    if limit is not None:
        with open("/proc/self/status", encoding="ascii", errors="replace") as status:
            locked = next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmLck:"))
        if locked + size > limit:
            raise OSError(f"memlock limit {limit} bytes, {locked} locked, {size} requested")
    available = memory_available()
    if available is None or available < size + MEMORY_RESERVE:
        raise OSError(f"insufficient RAM: {available} available, {size} requested plus reserve")


class _Table:
    """一個 blob 的所有映射。pin / release 只在單一工作執行緒執行。"""

    def __init__(self, path: Path, model: str) -> None:
        self.path, self.model = path, model
        self.stop = threading.Event()
        self.state = "pending"
        self.detail = ""
        self.locked_bytes = 0
        self.total_bytes = 0
        self._regions: list[tuple[int, int]] = []
        self._memory: _LinuxMemory | None = None
        self._deferred: tuple[int, list[tuple[int, int]]] | None = None

    def retry_after_release(self) -> None:
        # 切換時舊模型仍在回覆，可能暫時占滿額度。只有尚未開始讀取的查表可再試。
        if self._deferred is not None:
            self.pin()

    def pin(self) -> None:
        if self.stop.is_set():
            return
        try:
            if self._deferred is None:
                info = read_tables(self.path)
                if info["table_bytes"] < MIN_TABLE_BYTES:
                    self.state = "small"
                    return
                self._memory = _LinuxMemory()
                ranges = _aligned_ranges(info["tables"])
                self.total_bytes = sum(size for _, size in ranges)
                self._deferred = info["file_size"], ranges
            _check_budget(self.total_bytes)
            file_size, ranges = self._deferred
            self._deferred = None
            self.detail = ""
            self.state = "locking"
            started = time.monotonic()
            next_check = 256 << 20
            with self.path.open("rb") as handle:
                fd = handle.fileno()
                if os.fstat(fd).st_size != file_size:
                    raise OSError("model file changed while reading its header")
                for offset, size in ranges:
                    if self.stop.is_set():
                        return
                    address = self._memory.map(fd, offset, size)
                    self._regions.append((address, size))
                    for pos in range(0, size, CHUNK_BYTES):
                        if self.stop.is_set():
                            return
                        if self.locked_bytes >= next_check:
                            _check_budget(self.total_bytes - self.locked_bytes)
                            next_check = self.locked_bytes + (256 << 20)
                        chunk = min(CHUNK_BYTES, size - pos)
                        self._memory.lock(address + pos, chunk)
                        self.locked_bytes += chunk
            self.state = "locked"
            log.info("ollama warm: %s: locked %.2f GiB in %.1f s", self.model,
                     self.locked_bytes / (1 << 30), time.monotonic() - started)
        except Exception as e:
            self.detail = str(e)
            self.state = "fallback"
            log.warning("ollama warm: %s: using normal model I/O: %s", self.model, e)
        finally:
            if self.state != "locked" or self.stop.is_set():
                self.release()

    def release(self) -> None:
        while self._regions:
            self._memory.release(*self._regions.pop())
        if self.locked_bytes:
            log.info("ollama warm: %s: released %.2f GiB", self.model, self.locked_bytes / (1 << 30))
        self.locked_bytes = 0
        if self.stop.is_set():
            self.state = "released"


def _key(model: str) -> str:
    return model.strip().removesuffix(":latest")


class TableManager:
    """事件迴圈管理模型的使用狀態。單一工作執行緒依序釋放舊檔、鎖定新檔。"""

    def __init__(self) -> None:
        self._pool: ThreadPoolExecutor | None = None
        self._watcher: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._base = ""
        self._loaded: dict[str, tuple[str, tuple[str, ...]]] = {}
        self._users: Counter[str] = Counter()
        self._switched: set[str] = set()
        self._reloading: Counter[str] = Counter()
        self._revision = 0
        self._tables: dict[str, _Table] = {}
        self._last_ok = 0.0

    async def start(self) -> None:
        if self._pool or not OLLAMA_MODELS_DIR:
            return
        if not await asyncio.to_thread((Path(OLLAMA_MODELS_DIR) / "blobs").is_dir):
            return
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ollama-table")
        self._wake = asyncio.Event()
        self._base = settings_store.get_ollama_url()
        self._watcher = asyncio.create_task(self._watch())

    async def close(self) -> None:
        if self._watcher:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
            self._watcher = None
        self._loaded.clear()
        self._switched.clear()
        self._sync()
        if self._pool:
            pool, self._pool = self._pool, None
            await asyncio.to_thread(pool.shutdown)

    def _wanted(self, key: str) -> bool:
        return key not in self._reloading and (key not in self._switched or self._users[key] > 0)

    def _sync(self) -> None:
        if not self._pool:
            return
        owners = {blob: model for model, (_, blobs) in self._loaded.items()
                  if self._wanted(model) for blob in blobs}
        retired = self._tables.keys() - owners.keys()
        for name in retired:
            table = self._tables.pop(name)
            table.stop.set()
            self._pool.submit(table.release)
        if retired:
            for table in self._tables.values():
                self._pool.submit(table.retry_after_release)
        for name, model in owners.items():
            if name not in self._tables:
                path = Path(OLLAMA_MODELS_DIR) / "blobs" / name
                table = self._tables[name] = _Table(path, model)
                self._pool.submit(table.pin)

    def switch(self, previous: str, current: str) -> None:
        """切換只影響 WebUI 的查表鎖定，絕不要求 Ollama 卸載別人的模型。"""
        old, new = _key(previous), _key(current)
        if not self._pool or old == new:
            return
        if old:
            self._switched.add(old)
        self._switched.discard(new)
        self._sync()
        self._wake.set()

    @contextlib.contextmanager
    def using(self, model: str):
        """一個對話中途執行工具或等待回答時，仍保留模型的使用權。"""
        key = _key(model)
        if not self._pool:
            yield
            return
        if not self._users[key]:
            self._switched.discard(key)
        self._users[key] += 1
        self._sync()
        if key not in self._loaded:
            self._wake.set()
        try:
            yield
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                del self._users[key]
                self._sync()
                if key not in self._loaded:
                    self._wake.set()

    async def track(self, model: str, stream: AsyncIterator[str]) -> AsyncIterator[str]:
        with self.using(model):
            async with contextlib.aclosing(stream):
                async for event in stream:
                    yield event

    @contextlib.contextmanager
    def reloading(self, model: str):
        # 卸載再載入可能發生在兩次 /api/ps 之間，必須明確結束舊的生命週期。
        key = _key(model)
        self._revision += 1
        self._reloading[key] += 1
        self._switched.discard(key)
        self._loaded.pop(key, None)
        self._sync()
        try:
            yield
        finally:
            self._revision += 1
            self._reloading[key] -= 1
            if not self._reloading[key]:
                del self._reloading[key]
            self._wake.set()

    async def refresh(self, client: httpx.AsyncClient) -> None:
        revision = self._revision
        base = settings_store.get_ollama_url()
        if base != self._base:
            self._base = base
            self._loaded.clear()
            self._switched.clear()
            self._sync()
        resp = await client.get(f"{base}/api/ps")
        resp.raise_for_status()
        running = resp.json()["models"]
        if running is None:
            running = []
        if not isinstance(running, list):
            raise ValueError("invalid Ollama /api/ps response")
        latest = {}
        present = set()
        for item in running:
            name = item.get("name") or item.get("model")
            if not name:
                continue
            key, digest = _key(name), item.get("digest", "")
            present.add(key)
            if key in self._reloading:
                continue
            known = self._loaded.get(key)
            if known and known[0] == digest:
                latest[key] = known
            else:
                # 每次載入只查一次實體檔名，同名模型更新時不能使用舊的能力快取。
                try:
                    show = await client.post(f"{base}/api/show", json={"model": name})
                    show.raise_for_status()
                    source = show.json().get("modelfile") or ""
                    latest[key] = digest, tuple(dict.fromkeys(_BLOB_FROM.findall(source)))
                except (httpx.HTTPError, ValueError, AttributeError, TypeError) as e:
                    log.warning("ollama warm: cannot identify %s: %s", name, e)
        # 較早送出的 /api/ps 或 /api/show 回來時，模型可能已被重新載入。
        if revision != self._revision or base != settings_store.get_ollama_url():
            self._wake.set()
            return
        self._switched.intersection_update(present | self._users.keys())
        self._loaded = latest
        self._last_ok = time.monotonic()
        self._sync()

    async def _watch(self) -> None:
        async with httpx.AsyncClient(timeout=5) as client:
            while True:
                self._wake.clear()
                try:
                    await self.refresh(client)
                except Exception as e:
                    if self._loaded and time.monotonic() - self._last_ok > OFFLINE_GRACE:
                        log.warning("ollama warm: lost connection, releasing tables: %s", e)
                        self._loaded.clear()
                        self._sync()
                try:
                    async with asyncio.timeout(POLL_SECONDS):
                        await self._wake.wait()
                except TimeoutError:
                    pass

    def status(self) -> dict[str, Any]:
        # 同一份檔案只列一次，避免對使用別名的模型重複加總。
        tables = []
        for name, table in self._tables.items():
            models = [model for model, (_, blobs) in self._loaded.items()
                      if name in blobs and self._wanted(model)]
            tables.append({"models": models, "state": table.state, "locked_bytes": table.locked_bytes,
                           "total_bytes": table.total_bytes, "detail": table.detail})
        return {"enabled": self._pool is not None, "memlock_limit_bytes": _memlock_limit(), "tables": tables}


manager = TableManager()
