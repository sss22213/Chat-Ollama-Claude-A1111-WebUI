"""集中管理環境設定與預設值。"""
import os
from pathlib import Path

# 本機開發（run.sh）也讀專案根目錄的 .env，行為與 docker compose 一致；
# 已存在的環境變數優先（load_dotenv 預設不覆寫）。
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # 未安裝 python-dotenv 時照常運作（docker 由 compose 注入環境變數）
    pass

# 服務位址（docker 已對外發佈到主機）
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
A1111_URL = os.getenv("A1111_URL", "http://localhost:7860").rstrip("/")
# A1111（Forge Neo）與 Civitai Helper 的 MCP token（工具一律走 MCP；設定頁可覆寫）
A1111_MCP_TOKEN = os.getenv("A1111_MCP_TOKEN", "").strip()
CIVITAI_HELPER_MCP_TOKEN = os.getenv("CIVITAI_HELPER_MCP_TOKEN", "").strip()
# stable-diffusion.cpp 的 A1111 橋接層（圖片編輯技能 sdcpp-image-edit，經它的 /mcp 呼叫）；設定頁可覆寫
SDCPP_URL = os.getenv("SDCPP_URL", "http://127.0.0.1:7861").rstrip("/")
SDCPP_MCP_TOKEN = os.getenv("SDCPP_MCP_TOKEN", "").strip()
# MMD 動畫算圖服務 anime-render（mmd-animation 技能，經它的 /mcp 呼叫）；設定頁可覆寫
MMD_URL = os.getenv("MMD_URL", "http://127.0.0.1:5280").rstrip("/")
MMD_MCP_TOKEN = os.getenv("MMD_MCP_TOKEN", "").strip()
# Strata（本機 LLM 伺服器，OpenAI 相容 API）；API key 在設定頁填，STRATA_API_KEY 只當初始值
STRATA_URL = os.getenv("STRATA_URL", "http://localhost:8081").rstrip("/")
STRATA_API_KEY = os.getenv("STRATA_API_KEY", "").strip()

# 圖片落地目錄
DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent / "data"))
IMAGE_DIR = DATA_DIR / "images"
IMAGE_DIR.mkdir(parents=True, exist_ok=True)
# 圖片庫頁面：縮圖與搜尋索引的快取、刪除的圖先移到垃圾桶（可還原）。docker-compose.yml 各自掛載。
IMAGE_CACHE_DIR = Path(os.getenv("IMAGE_CACHE_DIR", DATA_DIR / "image-cache"))
IMAGE_TRASH_DIR = Path(os.getenv("IMAGE_TRASH_DIR", DATA_DIR / "image-trash"))

# 預設聊天模型（前端可覆寫）
DEFAULT_CHAT_MODEL = os.getenv("DEFAULT_CHAT_MODEL", "qwen3.5:35b")

# 預設 SD 生成參數（前端 ImageParamsPanel 可覆寫）
DEFAULT_IMAGE_SETTINGS = {
    "steps": 28,
    "cfg_scale": 5.0,
    "width": 1024,
    "height": 1024,
    "sampler_name": "Euler a",
    "seed": -1,
    # checkpoint 為空字串代表沿用 A1111 當前載入的模型
    "sd_model_checkpoint": "",
    # VAE / 文字編碼器（Forge models/VAE、models/text_encoder 的檔名，可多選、VAE 只能一個）；
    # 空清單代表自動（Anima 帶 qwen_3_06b_base + qwen_image_vae，其他沿用 Forge 目前的）
    "sd_modules": [],
    "negative_prompt": "",
    # img2img 重繪力度（0~1）
    "denoising_strength": 0.6,
}

# HTTP 逾時（生成圖片可能很久）
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "600"))
# 一則回覆最多跑幾秒（回覆在後端跑，網頁關了也不會停；這是防止失控一直跑的上限）
CHAT_RUN_TIMEOUT = float(os.getenv("CHAT_RUN_TIMEOUT", "7200"))

# ---- Claude CLI 引擎 ----
# 後端可選用本地已登入的 `claude`（Claude Code）CLI 當 AI 引擎。
CLAUDE_BIN = os.getenv("CLAUDE_BIN") or "claude"
# 回覆逾時（秒）
CLAUDE_TIMEOUT = float(os.getenv("CLAUDE_TIMEOUT", "300"))
# 額外傳給 claude 的旗標（空白分隔），需要時可加 --effort low 之類。
CLAUDE_EXTRA_ARGS = os.getenv("CLAUDE_EXTRA_ARGS", "").split()
# 下拉可選的 Claude 模型。可填別名（由 CLI 解析成該系列最新版，Claude Code 2.1.332：
# sonnet→Sonnet 5.5、opus→Opus 5.5、fable→Fable 5.2、haiku→Haiku 5.5）或完整 ID
# （claude-opus-4-8、claude-sonnet-4-6 …）；200K 模型可加 "[1m]" 後綴開 1M 視窗。
# 各模型的顯示名稱與 context 見 claude_client.MODEL_CATALOG。
CLAUDE_MODELS = [
    m.strip()
    for m in (os.getenv("CLAUDE_MODELS") or "sonnet,opus,fable,haiku").split(",")
    if m.strip()
]
# context 視窗：0（預設）＝依模型目錄（Fable/Opus 5.5/Opus 5/Opus 4.7+/Sonnet 5、5.5/Haiku 5.5
# 為 1M，Opus 4.6/Sonnet 4.6/Haiku 4.5 為 200K）；設正整數則所有 Claude 模型一律用該值。
CLAUDE_CONTEXT_LENGTH = int(os.getenv("CLAUDE_CONTEXT_LENGTH", "0"))

# ---- OpenAI Codex CLI 引擎 ----
# 後端可選用本地已登入的 `codex`（OpenAI Codex CLI）當 AI 引擎。
# 執行檔在容器內由 compose 掛載 ~/.codex（含 static binary 與 auth.json）；
# 路徑會自動在 CODEX_HOME/packages 下解析，也可用 CODEX_BIN 指定。
CODEX_BIN = os.getenv("CODEX_BIN", "")  # 空字串=自動解析（PATH 或 ~/.codex/packages）
CODEX_TIMEOUT = float(os.getenv("CODEX_TIMEOUT", "300"))
CODEX_EXTRA_ARGS = os.getenv("CODEX_EXTRA_ARGS", "").split()
# codex debug models（0.179.0，2026-12-25）的可見聊天模型。
# 快取優先。離線時仍保留每個模型的顯示名稱、context 和最高推理強度。
CODEX_CATALOG = {
    "gpt-6.3-astra": ("GPT-6.3-Astra", 272_000, "persistent"),
    "gpt-6.2-astra": ("GPT-6.2-Astra", 272_000, "ultra"),
    "gpt-6.2-sol": ("GPT-6.2-Sol", 500_000, "ultra"),
    "gpt-6.1-terra": ("GPT-6.1 Terra", 500_000, "ultra"),
    "gpt-6.1-sol": ("GPT-6.1-Sol", 500_000, "ultra"),
    "gpt-6-astra": ("GPT-6-Astra", 272_000, "ultra"),
    "gpt-6-sol": ("GPT-6-Sol", 272_000, "ultra"),
    "gpt-6-luna": ("GPT-6-Luna", 272_000, "max"),
    "gpt-5.6-luna": ("GPT-5.6-Luna", 272_000, "max"),
}
CODEX_MODELS = [
    m.strip()
    for m in (os.getenv("CODEX_MODELS") or ",".join(CODEX_CATALOG)).split(",")
    if m.strip()
]
# 目錄和快取都沒有該模型時的 context 後備值
CODEX_CONTEXT_LENGTH = int(os.getenv("CODEX_CONTEXT_LENGTH", "272000"))
# 沙箱模式：read-only / workspace-write / danger-full-access / bypass
# 容器內若因 landlock 不可用導致沙箱建立失敗，可改成 bypass（容器本身即隔離邊界）。
CODEX_SANDBOX_MODE = os.getenv("CODEX_SANDBOX_MODE", "read-only")

# ---- Google Gemini（已登入的 Antigravity CLI）----
GEMINI_BIN = os.getenv("GEMINI_BIN") or "agy"
GEMINI_CREDS_DIR = Path(os.getenv("GEMINI_CREDS_DIR") or "~/.gemini/antigravity-cli").expanduser().resolve()
GEMINI_TIMEOUT = float(os.getenv("GEMINI_TIMEOUT", "300"))
GEMINI_MODELS = [m.strip() for m in os.getenv("GEMINI_MODELS", "").split(",") if m.strip()]
# 模型清單未提供 context，聊天時會優先採用 ACP usage_update 回報的容量。
GEMINI_CONTEXT_LENGTH = int(os.getenv("GEMINI_CONTEXT_LENGTH", "1048576"))

# ---- 提示詞歷史（sd-webui-prompt-history 擴充）----
# 指向該擴充的 data 目錄（含 data.json 與 <id>.jpg）。空字串＝功能停用。
# docker 模式由 compose 固定掛到 /data/prompt-history；本機開發可直接指主機路徑。
PROMPT_HISTORY_DIR = os.getenv("PROMPT_HISTORY_DIR", "").strip()

# ---- Ollama 的模型檔（查表型模型的預讀，見 ollama_warm.py）----
# Ollama 的 models 目錄（底下有 blobs/），唯讀就好。有設、而且模型帶著留在檔案裡的大查表（Qwen4）時，
# 聊天送出前會先把查表讀進記憶體。空字串＝功能關閉。docker 模式由 compose 固定掛到 /ollama-models。
OLLAMA_MODELS_DIR = os.getenv("OLLAMA_MODELS_DIR", "").strip()

# ---- 技能（Agent Skills）外掛 ----
# 放 SKILL.md 外掛的目錄；每個子資料夾＝一個技能（SKILL.md + 選用 references/ scripts/）。
# 相容 Anthropic / Codex 的 Agent Skill 格式，社群 skill 可直接放進來。
SKILLS_DIR = Path(os.getenv("SKILLS_DIR", Path(__file__).parent / "skills"))
# 注入給模型的技能提示詞長度上限（字元）的「初始值」；0＝無上限（預設）。
# 實際值可在 ⚙️ 設定 → 技能目錄 調整並持久化（settings_store.skill_max_chars）；
# 設了上限時可保護 context 較小的本地模型。
SKILL_MAX_CHARS = int(os.getenv("SKILL_MAX_CHARS", "0") or 0)
# 技能腳本（設定頁「允許技能執行腳本」開啟後，模型可用 run_skill_script 跑技能內的 *.py）。
# 腳本只拿到最小環境；此處列出的環境變數名稱（逗號分隔，例如 API token）若存在於
# 後端環境才會一併透傳給腳本。另外 DATA_DIR/skill-work/<技能>/.env 的內容也會帶入。
SKILL_SCRIPT_ENV = [
    s.strip() for s in os.getenv("SKILL_SCRIPT_ENV", "").split(",") if s.strip()
]
# 單次腳本執行的秒數上限（tools.json 可縮短、不可超過）；逾時直接 kill。
SKILL_SCRIPT_TIMEOUT = float(os.getenv("SKILL_SCRIPT_TIMEOUT", "300"))

# ---- LangGraph 工作流（官方 langgraph.json + Python 專案）----
# 專案放在 LANGGRAPH_DIR/<專案>/；每個專案的 venv 在 LANGGRAPH_ENV_DIR/<專案>/（依 dependencies 安裝），
# 執行紀錄在 LANGGRAPH_RUNS_DIR，執行時的工作目錄（HOME）在 LANGGRAPH_WORK_DIR。
# docker-compose.yml 把這四個資料夾各自掛進容器；新增資料夾時也要一併加進去。
# 執行要先在工作流頁面開啟「允許執行」（settings_store.langgraph_enabled，預設關）。
LANGGRAPH_DIR = Path(os.getenv("LANGGRAPH_DIR", DATA_DIR / "langgraph"))
LANGGRAPH_ENV_DIR = Path(os.getenv("LANGGRAPH_ENV_DIR", DATA_DIR / "langgraph-envs"))
LANGGRAPH_RUNS_DIR = Path(os.getenv("LANGGRAPH_RUNS_DIR", DATA_DIR / "langgraph-runs"))
LANGGRAPH_WORK_DIR = Path(os.getenv("LANGGRAPH_WORK_DIR", DATA_DIR / "langgraph-work"))
# 單次執行 / 安裝依賴的秒數上限；逾時直接 kill
LANGGRAPH_RUN_TIMEOUT = float(os.getenv("LANGGRAPH_RUN_TIMEOUT", "1800"))
LANGGRAPH_INSTALL_TIMEOUT = float(os.getenv("LANGGRAPH_INSTALL_TIMEOUT", "1200"))

# ---- 伺服器端目錄瀏覽 / 圖片目錄 白名單 ----
# /api/browse、/api/browse/mkdir 與圖片儲存位置只能落在這些根目錄之內
# （冒號分隔，如 PATH）。預設：家目錄與 DATA_DIR。避免後端一旦對外綁定，
# 整台機器的檔案系統被任意瀏覽或寫入。
BROWSE_ROOTS = [
    Path(p).expanduser().resolve()
    for p in os.getenv("BROWSE_ROOTS", f"{Path.home()}:{DATA_DIR}").split(":")
    if p.strip()
]

# CORS 允許來源（Vite dev server）
CORS_ORIGINS = os.getenv(
    "CORS_ORIGINS",
    "http://localhost:5273,http://127.0.0.1:5273,"
    "http://localhost:5173,http://127.0.0.1:5173",
).split(",")
