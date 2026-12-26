// 後端 API：REST + SSE 串流

// refresh：後端先清掉模型能力快取（ollama create 覆蓋同名模型後能力可能變了）
export async function fetchModels(engine = "ollama", refresh = false) {
  const r = await fetch(
    `/api/models?engine=${encodeURIComponent(engine)}${refresh ? "&refresh=true" : ""}`
  );
  if (!r.ok) throw new Error("無法取得模型清單");
  return r.json();
}

// 只讀取 WebUI 後端已記錄的狀態，不會啟動 Ollama 模型。
export async function fetchLookupStatus(signal) {
  const r = await fetch("/api/ollama/lookup", { signal, cache: "no-store" });
  if (!r.ok) throw new Error(r.statusText);
  return r.json();
}

// 只通知後端切換查表。切換模型不等待網路，也不要求 Ollama 載入或卸載模型。
export function notifyOllamaSelection(previous, current) {
  if (previous === current) return;
  fetch("/api/ollama/selection", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ previous, current }),
  }).catch(() => {});
}

// 把 Ollama 模型卸載後用聊天的 num_ctx 重新載入；回傳 {seconds, size, size_vram, ...}
export async function reloadOllamaModel(model, numCtx) {
  const r = await fetch("/api/ollama/reload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model, num_ctx: numCtx }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "重新載入失敗");
  return r.json();
}

export async function fetchEngines() {
  try {
    const r = await fetch("/api/engines");
    return await r.json();
  } catch {
    return { ollama: true, claude_cli: false, codex: false, gemini: false, strata: false };
  }
}

export async function fetchSdModels() {
  const r = await fetch("/api/sd-models");
  if (!r.ok) throw new Error("無法取得 SD 模型");
  return r.json();
}

// Forge 能選的 VAE / 文字編碼器：[{name, kind: "vae" | "text_encoder"}]（圖片設定的多選）
export async function fetchForgeModules() {
  const r = await fetch("/api/sd-modules");
  if (!r.ok) throw new Error("無法取得 VAE / 文字編碼器清單");
  return r.json();
}

export async function fetchSamplers() {
  const r = await fetch("/api/samplers");
  if (!r.ok) throw new Error("無法取得取樣器");
  return r.json();
}

export async function fetchDefaults() {
  const r = await fetch("/api/defaults");
  if (!r.ok) throw new Error("無法取得預設值");
  return r.json();
}

// ---- 圖片儲存位置 ----
export async function fetchStorage() {
  const r = await fetch("/api/storage");
  if (!r.ok) throw new Error("無法取得儲存設定");
  return r.json();
}

export async function setStorage(imageDir) {
  const r = await fetch("/api/storage", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ image_dir: imageDir }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "設定失敗");
  return r.json();
}

// ---- 伺服器端資料夾瀏覽 ----
export async function browseDir(path) {
  const url = path ? `/api/browse?path=${encodeURIComponent(path)}` : "/api/browse";
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "無法瀏覽");
  return r.json();
}

export async function makeDir(path, name) {
  const r = await fetch("/api/browse/mkdir", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, name }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "建立失敗");
  return r.json();
}

// ---- 服務來源（Ollama / A1111 / Strata）----
export async function fetchSources() {
  const r = await fetch("/api/sources");
  if (!r.ok) throw new Error("無法取得來源設定");
  return r.json();
}

export async function saveSources(payload) {
  const r = await fetch("/api/sources", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "儲存失敗");
  return r.json();
}

export async function testSource(cfg) {
  const r = await fetch("/api/sources/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cfg),
  });
  if (!r.ok) throw new Error("測試失敗");
  return r.json();
}

export async function listDockerContainers() {
  const r = await fetch("/api/docker/containers");
  if (!r.ok) return { available: false, containers: [], reason: "請求失敗" };
  return r.json();
}

// ---- Web 搜尋設定 ----
export async function fetchWeb() {
  const r = await fetch("/api/web");
  if (!r.ok) throw new Error("無法取得 web 設定");
  return r.json();
}

export async function saveWeb(payload) {
  const r = await fetch("/api/web", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "儲存失敗");
  return r.json();
}

export async function testWeb() {
  const r = await fetch("/api/web/test", { method: "POST" });
  if (!r.ok) return { ok: false, detail: "請求失敗" };
  return r.json();
}

// ---- PNG Info：讀取圖片內嵌的生成參數 ----
export async function readPngInfo(image) {
  const r = await fetch("/api/png-info", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ image }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "讀取失敗");
  return r.json();
}

// ---- 提示詞歷史（讀取 sd-webui-prompt-history 擴充的紀錄）----
export async function fetchPromptHistory(page = 1, q = "", pageSize = 24) {
  const params = new URLSearchParams({ page, q, page_size: pageSize });
  const r = await fetch(`/api/prompt-history?${params}`);
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "無法取得歷史");
  return r.json();
}

// 縮圖 URL（後端即時縮放並快取）
export const promptHistoryThumb = (id, size = 256) =>
  `/api/prompt-history/${encodeURIComponent(id)}/thumb?size=${size}`;

// 歷史資料目錄（env 當預設、UI 可覆寫）
export async function fetchPromptHistoryDir() {
  const r = await fetch("/api/prompt-history-dir");
  if (!r.ok) throw new Error("無法取得歷史目錄設定");
  return r.json();
}

export async function savePromptHistoryDir(dir) {
  const r = await fetch("/api/prompt-history-dir", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dir }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "設定失敗");
  return r.json();
}

// ---- WAI 角色關鍵字搜尋 ----
export async function fetchCharacters(q = "", limit = 80) {
  const params = new URLSearchParams({ q, limit });
  const r = await fetch(`/api/booru-characters?${params}`);
  if (!r.ok) throw new Error("無法取得角色清單");
  return r.json();
}

// ---- LoRA 清單 + 觸發詞 ----
// limit=0（預設）代表不限制，後端會回傳全部 LoRA。
export async function fetchLoras(q = "", limit = 0) {
  const params = new URLSearchParams({ q, limit });
  const r = await fetch(`/api/loras?${params}`);
  if (!r.ok) throw new Error("無法取得 LoRA 清單");
  return r.json();
}

export async function refreshLoras() {
  const r = await fetch("/api/loras/refresh", { method: "POST" });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "重新整理失敗");
  return r.json();
}

// LoRA 內容分類（Civitai 標籤）的背景抓取進度：{total, done, running}
export async function fetchLoraMetaStatus() {
  const r = await fetch("/api/loras/meta-status");
  if (!r.ok) throw new Error("無法取得分類進度");
  return r.json();
}

// 「更新分類」：後端背景重新向 Civitai 查詢全部 LoRA 的分類，回傳進度
export async function refreshLoraCategories() {
  const r = await fetch("/api/loras/meta-refresh", { method: "POST" });
  if (!r.ok) throw new Error("無法開始更新分類");
  return r.json();
}

// 重新讀取一個 LoRA 的 Civitai 資料（來源、分類、作者），回傳更新後的項目
export async function refreshOneLora(name) {
  const r = await fetch("/api/loras/refresh-one", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "更新失敗");
  return r.json();
}

// LoRA 的 Civitai 範例圖與提示詞（經 A1111 的 Civitai Helper）
export async function fetchLoraExamples(name) {
  const r = await fetch(`/api/loras/examples?${new URLSearchParams({ name })}`);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "無法取得範例圖");
  return r.json();
}

// 把 LoRA 的 Civitai 範例圖全部存到 A1111 的模型旁邊；回傳 {downloaded, existed, skipped_nsfw, failed}
export async function downloadLoraExamples(name) {
  const r = await fetch("/api/loras/download-examples", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "下載範例圖失敗");
  return r.json();
}

// 永久刪除 LoRA（模型檔、預覽圖、範例圖一起刪），後端會重掃清單
export async function deleteLora(name) {
  const r = await fetch("/api/loras/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "刪除失敗");
  return r.json();
}

// 漫畫作品裡用到、但目前沒有的 LoRA 名稱（改名 / 刪除後失效），附建議的替換：{missing: [...]}
export async function fetchLoraReferences() {
  const r = await fetch("/api/loras/references");
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "無法檢查 LoRA 引用");
  return r.json();
}

// 把漫畫作品裡的 <lora:舊名:…> 換成新名：mapping {舊名: 新名}；回 {projects: [{id, title, count}]}
export async function replaceLoraReferences(mapping) {
  const r = await fetch("/api/loras/replace-references", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mapping }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "替換失敗");
  return r.json();
}

// 縮圖 URL（後端代理 A1111 預覽圖 + 即時縮放快取；無預覽回 404）
export const loraThumb = (name, size = 96) =>
  `/api/lora-thumb?name=${encodeURIComponent(name)}&size=${size}`;

// ---- 前端 UI 設定（後端持久化、跨裝置同步）----
export async function fetchUiSettings() {
  const r = await fetch("/api/ui-settings");
  if (!r.ok) throw new Error("無法取得設定");
  return r.json();
}

export async function saveUiSettings(settings) {
  const r = await fetch("/api/ui-settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
  if (!r.ok) throw new Error("儲存設定失敗");
  return r.json();
}

// ---- 對話紀錄（後端持久化、跨裝置）----
export async function listConversations() {
  const r = await fetch("/api/conversations");
  if (!r.ok) throw new Error("無法取得對話清單");
  return r.json();
}

export async function getConversation(id) {
  const r = await fetch(`/api/conversations/${encodeURIComponent(id)}`);
  if (!r.ok) throw new Error("無法取得對話");
  return r.json();
}

// base：這份資料以哪個版本為基礎（上次從後端拿到的 updated_at；null＝從沒存過的新對話）。
// 後端已經比較新、或對話已在別處刪除 → 409：丟出的錯誤帶 status、reason（stale / deleted）與 current（目前版本）
export async function putConversation(conv, base) {
  const r = await fetch(`/api/conversations/${encodeURIComponent(conv.id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...conv, base_updated_at: base ?? null }),
  });
  if (r.status === 409) {
    const d = (await r.json().catch(() => ({}))).detail || {};
    const err = new Error(d.message || "對話在別處有更新");
    err.status = 409;
    err.reason = d.reason;
    err.current = d.current || null;
    throw err;
  }
  if (!r.ok) throw new Error("儲存對話失敗");
  return r.json();
}

export async function deleteConversationRemote(id) {
  const r = await fetch(`/api/conversations/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!r.ok) throw new Error("刪除對話失敗");
  return r.json();
}

// ---- 漫畫作品（伺服器端永久保存；瀏覽器 localStorage 只是快取）----
export async function listComics() {
  const r = await fetch("/api/comics");
  if (!r.ok) throw new Error("無法取得作品清單");
  return r.json();
}

export async function getComic(id) {
  const r = await fetch(`/api/comics/${encodeURIComponent(id)}`);
  if (!r.ok) {
    const e = new Error(r.status === 404 ? "找不到作品" : "無法取得作品");
    e.status = r.status;
    throw e;
  }
  return r.json();
}

export async function putComic(comic) {
  const r = await fetch(`/api/comics/${encodeURIComponent(comic.id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(comic),
  });
  if (!r.ok) throw new Error("儲存作品失敗");
  return r.json();
}

export async function deleteComicRemote(id) {
  const r = await fetch(`/api/comics/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!r.ok) throw new Error("刪除作品失敗");
  return r.json();
}

// 分鏡版本：伺服器端不設上限；清單只有摘要，預覽 / 回復才取整份
export async function listComicVersions(id) {
  const r = await fetch(`/api/comics/${encodeURIComponent(id)}/versions`);
  if (!r.ok) throw new Error("無法取得版本清單");
  return r.json();
}

export async function getComicVersion(id, versionId) {
  const r = await fetch(
    `/api/comics/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}`
  );
  if (!r.ok) throw new Error(r.status === 404 ? "找不到版本" : "無法取得版本");
  return r.json();
}

export async function addComicVersion(id, version) {
  const r = await fetch(`/api/comics/${encodeURIComponent(id)}/versions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(version),
  });
  if (!r.ok) throw new Error("儲存版本失敗");
  return r.json();
}

export async function deleteComicVersionRemote(id, versionId) {
  const r = await fetch(
    `/api/comics/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}`,
    { method: "DELETE" }
  );
  if (!r.ok) throw new Error("刪除版本失敗");
  return r.json();
}

export async function saveComicPage(id, dataUrl) {
  const r = await fetch(`/api/comics/${encodeURIComponent(id)}/page`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ image: dataUrl }),
  });
  if (!r.ok) throw new Error("儲存整頁圖失敗");
  return r.json();
}

// ---- 技能（Agent Skills）外掛 ----
export async function fetchSkills() {
  try {
    const r = await fetch("/api/skills");
    if (!r.ok) return [];
    return await r.json();
  } catch {
    return [];
  }
}

export async function fetchSkill(slug) {
  const r = await fetch(`/api/skills/${encodeURIComponent(slug)}`);
  if (!r.ok) throw new Error("無法取得技能");
  return r.json();
}

export async function createSkill(slug, content) {
  const r = await fetch("/api/skills", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slug, content }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "建立失敗");
  return r.json();
}

export async function updateSkill(slug, content) {
  const r = await fetch(`/api/skills/${encodeURIComponent(slug)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "儲存失敗");
  return r.json();
}

export async function deleteSkill(slug) {
  const r = await fetch(`/api/skills/${encodeURIComponent(slug)}`, {
    method: "DELETE",
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "刪除失敗");
  return r.json();
}

// 技能目錄（env 當預設、UI 可覆寫）
export async function fetchSkillsDir() {
  const r = await fetch("/api/skills-dir");
  if (!r.ok) throw new Error("無法取得技能目錄設定");
  return r.json();
}

export async function saveSkillsDir(dir) {
  const r = await fetch("/api/skills-dir", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dir }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "設定失敗");
  return r.json();
}

// 技能提示詞長度上限（字元，0＝無上限）；回傳與 fetchSkillsDir 相同的狀態物件
export async function saveSkillMaxChars(value) {
  const r = await fetch("/api/skills-max-chars", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value: Number(value) || 0 }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "設定失敗");
  return r.json();
}

// 允許技能執行腳本（run_skill_script）；回傳與 fetchSkillsDir 相同的狀態物件
export async function saveSkillScripts(enabled) {
  const r = await fetch("/api/skills-scripts", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: !!enabled }),
  });
  if (!r.ok)
    throw new Error((await r.json().catch(() => ({}))).detail || "設定失敗");
  return r.json();
}

export async function fetchHealth() {
  try {
    const r = await fetch("/api/health");
    return await r.json();
  } catch {
    return { ollama: false, a1111: false };
  }
}

// 手動 /image 後備
export async function generateImage(prompt, imageSettings, signal) {
  const r = await fetch("/api/generate-image", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    signal,
    body: JSON.stringify({ prompt, image_settings: imageSettings }),
  });
  if (!r.ok) {
    const detail = await r.text();
    throw new Error(detail || "圖片生成失敗");
  }
  return r.json();
}

/**
 * 串流聊天。透過 fetch + ReadableStream 解析 SSE。
 * onEvent 會收到後端的每個事件物件。回傳 AbortController 供中斷。
 */
export async function compactConversation(model, messages, numCtx, engine = "ollama", think) {
  const r = await fetch("/api/compact", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // think：Ollama 思考型模型摘要時是否先思考（沿用聊天設定的開關）
    body: JSON.stringify({ model, messages, num_ctx: numCtx, engine, think }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "壓縮失敗");
  return r.json();
}

export function streamChat(
  {
    model,
    messages,
    toolsEnabled,
    webEnabled,
    imageSettings,
    think,
    numCtx,
    imageSources,
    engine,
    effort,
    skill,
    agentConfig,
    conversationId,
    messageId,
  },
  onEvent,
  onDone,
  onError
) {
  return readChatEvents(
    "/api/chat",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model,
        messages,
        tools_enabled: toolsEnabled,
        web_enabled: webEnabled,
        image_settings: imageSettings,
        think,
        num_ctx: numCtx,
        image_sources: imageSources,
        engine,
        effort,
        skill,
        agent_config: agentConfig?.enabled ? agentConfig : undefined,
        conversation_id: conversationId,
        message_id: messageId,
      }),
    },
    onEvent,
    onDone,
    onError
  );
}

// 接上進行中的回覆：先收到 snapshot（目前內容），之後跟 streamChat 一樣收事件
export const followChatRun = (convId, onEvent, onDone, onError) =>
  readChatEvents(`/api/chat/runs/${encodeURIComponent(convId)}/stream`, {}, onEvent, onDone, onError);

export async function getChatRun(convId) {
  const r = await fetch(`/api/chat/runs/${encodeURIComponent(convId)}`);
  if (!r.ok) throw new Error(`伺服器錯誤 (${r.status})`);
  return r.json();
}

export async function sendRunInput(id, messageId, text, questionId) {
  const r = await fetch(`/api/chat/runs/${encodeURIComponent(id)}/input`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message_id: messageId, text, question_id: questionId }),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => ({}))).detail;
    throw new Error(typeof detail === "string" ? detail : `HTTP ${r.status}`);
  }
}

export async function cancelChatRun(convId, messageId) {
  const query = messageId ? `?message_id=${encodeURIComponent(messageId)}` : "";
  const r = await fetch(`/api/chat/runs/${encodeURIComponent(convId)}/cancel${query}`, { method: "POST" });
  if (!r.ok) throw new Error(`伺服器錯誤 (${r.status})`);
  return r.json();
}

// 後端沒事件時每 10 秒送一次 ping；這麼久什麼都沒收到＝連線其實死了（瀏覽器不一定會發現）
const STALL_MS = 30_000;

function readChatEvents(url, init, onEvent, onDone, onError) {
  const controller = new AbortController();
  let stalled = false;
  let watchdog;
  const alive = () => {
    clearTimeout(watchdog);
    watchdog = setTimeout(() => {
      stalled = true;
      controller.abort();
    }, STALL_MS);
  };

  (async () => {
    try {
      const resp = await fetch(url, { ...init, signal: controller.signal });

      if (!resp.ok || !resp.body) {
        // 後端的說明（例如 409「這個對話還在回覆中」）比狀態碼看得懂
        const detail = resp.ok ? null : await resp.json().then((d) => d?.detail, () => null);
        const err = new Error(typeof detail === "string" && detail ? detail : `伺服器錯誤 (${resp.status})`);
        err.status = resp.status;
        throw err;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      alive();

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        alive();
        buffer += decoder.decode(value, { stream: true });

        // SSE 事件以空行分隔
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";
        for (const part of parts) {
          const line = part.trim();
          if (!line.startsWith("data:")) continue;
          const json = line.slice(5).trim();
          if (!json) continue;
          try {
            onEvent(JSON.parse(json));
          } catch {
            /* 略過解析失敗的片段 */
          }
        }
      }
      onDone?.();
    } catch (e) {
      if (e.name === "AbortError" && !stalled) {
        onDone?.();
      } else {
        onError?.(stalled ? new Error("連線中斷") : e);
      }
    } finally {
      clearTimeout(watchdog);
    }
  })();

  return controller;
}
