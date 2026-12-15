"""Ollama 的「查表型」模型（Qwen4 這類）：送給 Ollama 之前，先把查表那一段讀進記憶體。

有些 GGUF 帶著一張很大的查表，llama.cpp 不會把它搬到顯示卡，而是留在模型檔裡：Qwen4 的
`per_layer_token_embd.weight` 有 13.4 GiB。Ollama 把檔案映射進記憶體，邊算邊從檔案讀這張表，
所以在這一段進到作業系統的 page cache 之前，每個 token 都在等硬碟；模型檔放在傳統硬碟時，
prompt 一秒只讀得了一百個左右的 token，回覆要晚好幾分鐘才開始。把那一段循序讀一次，它就在
cache 裡了。page cache 是主機核心的，這個容器讀過，Ollama 的容器也用得到（兩邊掛的是同一批檔案）。

做法：
1. 模型 → 模型檔：/api/show 的 Modelfile 裡的 `FROM …/blobs/sha256-…`，對到 OLLAMA_MODELS_DIR/blobs。
2. 只讀 GGUF 標頭，找名稱以 `token_embd.weight` 結尾的張量在檔案裡的位置；張量的長度＝到下一個
   張量位置的距離，不必查量化格式。合計不到 1 GiB 的不處理（一般模型的詞嵌入很小）。
3. 在不在記憶體：在那一段隨機讀幾十頁（關掉預讀）計時，慢的就是去讀了硬碟。不能用 mincore()：
   對不是檔案擁有者的程序，核心一律回報「都在記憶體」。這個估計分不出 page cache 和快的 SSD，
   沒關係：兩種情況都不必先讀。
4. 不在就循序讀一遍，期間送進度事件給聊天畫面；讀完才把請求交給 Ollama。

沒掛模型目錄（OLLAMA_MODELS_DIR 沒設或不是 Ollama 的 models 目錄）＝這個功能關閉。
任何一步失敗都只記 log，聊天照常送出。
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import struct
import time
from pathlib import Path
from typing import Any, AsyncIterator

import ollama_client
from config import OLLAMA_MODELS_DIR

log = logging.getLogger("webui")

TABLE_SUFFIX = "token_embd.weight"
MIN_TABLE_BYTES = 1 << 30      # 查表合計小於這個不處理
MEMORY_RESERVE = 2 << 30       # 讀進來之後至少還要剩這麼多可用記憶體，不然不讀（會把別的東西擠出去）
CHUNK_BYTES = 8 << 20
PROBE_SAMPLES = 32
PROBE_BUDGET = 2.0             # 估計最多花幾秒
SLOW_READ_MS = 1.0             # 單頁讀超過這個＝去讀了硬碟
RESIDENT_TTL = 30.0            # 剛確認在記憶體的檔案，這段時間內不再估（判斷呼叫和聊天連著來）
TICK = 0.5                     # 進度事件的間隔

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


def probe(path: str | os.PathLike, ranges: list[tuple[int, int]], samples: int = PROBE_SAMPLES,
          budget: float = PROBE_BUDGET) -> float:
    """那幾段有多少比例不在記憶體（0～1）：隨機讀單頁計時，慢的算不在。"""
    page = os.sysconf("SC_PAGE_SIZE")
    total = sum(n for _, n in ranges)
    if total <= 0:
        return 0.0
    times: list[float] = []
    stop = time.monotonic() + budget
    fd = os.open(path, os.O_RDONLY)
    try:
        for start, length in ranges:
            os.posix_fadvise(fd, start, length, os.POSIX_FADV_RANDOM)
        for _ in range(samples):
            if times and time.monotonic() > stop:
                break
            point = random.randrange(total)
            for start, length in ranges:
                if point < length:
                    offset = start + point
                    break
                point -= length
            began = time.perf_counter_ns()
            os.pread(fd, page, offset - offset % page)
            times.append((time.perf_counter_ns() - began) / 1e6)
    finally:
        os.close(fd)
    return sum(t > SLOW_READ_MS for t in times) / len(times)


def memory_available() -> int | None:
    """/proc/meminfo 的 MemAvailable（位元組）；讀不到回 None。"""
    try:
        with open("/proc/meminfo", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def models_dir() -> Path | None:
    """掛進來的 Ollama models 目錄（底下要有 blobs/）；沒有回 None＝功能關閉。"""
    if not OLLAMA_MODELS_DIR:
        return None
    base = Path(OLLAMA_MODELS_DIR)
    return base if (base / "blobs").is_dir() else None


# ---- 讀取工作：同一個檔案同時只讀一次，別的聊天等同一個 ----
class _Job:
    def __init__(self, path: Path, ranges: list[tuple[int, int]]) -> None:
        self.path, self.ranges = path, ranges
        self.total = sum(n for _, n in ranges)
        self.done = 0
        self.started = time.monotonic()
        self.error: str | None = None
        self.task: asyncio.Task | None = None

    def read(self) -> None:
        view = memoryview(bytearray(CHUNK_BYTES))
        fd = os.open(self.path, os.O_RDONLY)
        try:
            for start, length in self.ranges:
                os.posix_fadvise(fd, start, length, os.POSIX_FADV_SEQUENTIAL)
                pos, end = start, start + length
                while pos < end:
                    got = os.preadv(fd, [view[: min(CHUNK_BYTES, end - pos)]], pos)
                    if got <= 0:
                        raise OSError("模型檔比標頭寫的短")
                    pos += got
                    self.done += got
        finally:
            os.close(fd)

    def event(self) -> dict[str, Any]:
        seconds = max(time.monotonic() - self.started, 1e-6)
        return {"type": "warm", "state": "reading", "done": self.done, "total": self.total,
                "value": self.done / self.total if self.total else 1.0, "rate": self.done / seconds}


_jobs: dict[str, _Job] = {}
_headers: dict[tuple[str, int, int], dict[str, Any]] = {}  # (路徑, 大小, mtime) → read_tables 的結果
_resident: dict[str, float] = {}  # 路徑 → 最近一次確認在記憶體的時間


def _tables_of(path: Path) -> dict[str, Any]:
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _headers:
        _headers[key] = read_tables(path)
    return _headers[key]


async def _plan(model: str) -> list[tuple[Path, list[tuple[int, int]]]]:
    """這個模型要先讀的 (模型檔, 那幾段)；沒有查表、檔案沒掛進來就空清單。"""
    base = models_dir()
    if base is None:
        return []
    out = []
    for name in await ollama_client.model_blobs(model):
        path = base / "blobs" / name
        if not path.is_file():
            continue
        try:
            info = await asyncio.to_thread(_tables_of, path)
        except (GGUFError, OSError) as e:
            log.info("ollama warm: %s: cannot read header of %s: %s", model, name, e)
            continue
        if info["table_bytes"] >= MIN_TABLE_BYTES:
            out.append((path, merged_ranges(info["tables"])))
    return out


async def ensure(model: str) -> AsyncIterator[dict[str, Any]]:
    """送給 Ollama 之前呼叫：模型有查表、而且不在記憶體，就先讀進來。
    讀的期間每半秒 yield 一個 {"type": "warm", "state": "reading", …}，結束（或失敗）yield state="done"。
    不需要讀就什麼都不 yield。呼叫端中途不等了（使用者按停止）也沒關係，讀取照樣在背景讀完。"""
    try:
        plan = await _plan(model)
    except Exception as e:  # noqa: BLE001 — 預讀失敗不能擋住聊天
        log.warning("ollama warm: %s: %s", model, e)
        return
    for path, ranges in plan:
        key = str(path)
        job = _jobs.get(key)
        if job is None:
            if time.monotonic() - _resident.get(key, -1e9) < RESIDENT_TTL:
                continue
            try:
                missing = await asyncio.to_thread(probe, path, ranges)
            except OSError as e:
                log.info("ollama warm: %s: probe failed: %s", model, e)
                continue
            if missing <= 0.1:
                _resident[key] = time.monotonic()
                continue
            total = sum(n for _, n in ranges)
            available = memory_available()
            if available is not None and total + MEMORY_RESERVE > available:
                log.warning("ollama warm: %s: table %.1f GiB but only %.1f GiB memory available; not reading",
                            model, total / (1 << 30), available / (1 << 30))
                continue
            job = _jobs.get(key)  # 上面等的時候別的聊天可能已經開始讀了
            if job is None:
                job = _jobs[key] = _Job(path, ranges)
                job.task = asyncio.create_task(_run(key, job, model))
        while not job.task.done():
            yield job.event()
            await asyncio.wait({job.task}, timeout=TICK)
        yield {"type": "warm", "state": "done", "total": job.total, "error": job.error,
               "seconds": round(time.monotonic() - job.started, 1)}


async def _run(key: str, job: _Job, model: str) -> None:
    try:
        await asyncio.to_thread(job.read)
        _resident[key] = time.monotonic()
        seconds = time.monotonic() - job.started
        log.info("ollama warm: %s: read %.1f GiB lookup table in %.0f s (%.0f MB/s)", model,
                 job.total / (1 << 30), seconds, job.total / (1 << 20) / max(seconds, 1e-6))
    except Exception as e:  # noqa: BLE001
        job.error = str(e)
        log.warning("ollama warm: %s: read failed: %s", model, e)
    finally:
        _jobs.pop(key, None)
