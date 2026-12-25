import { modelLabel } from "../components/EngineOptions";
import { useState } from "react";
import {
  Wand2,
  Loader2,
  Images,
  Plus,
  Trash2,
  AlertCircle,
  ChevronRight,
  ChevronDown,
  PenLine,
} from "lucide-react";
import { useComic } from "../store/comic";
import { useChat } from "../store/chat";
import { useCT } from "./comicI18n";
import { fetchComicSystemDefault } from "../lib/comicApi";
import CharacterCast from "./CharacterCast";
import VersionList from "./VersionList";
import ModulePicker from "../components/ModulePicker";
import { noticeText } from "./notices";

function Labeled({ label, children }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-medium text-gray-400">{label}</span>
      {children}
    </label>
  );
}

const inputCls =
  "w-full rounded-md border border-ink-600 bg-ink-800 px-2 py-1.5 text-sm outline-none focus:border-ink-500";

export default function ScriptPanel() {
  const ct = useCT();
  const c = useComic();
  const samplers = useChat((s) => s.samplers);
  const sdModels = useChat((s) => s.sdModels);
  const health = useChat((s) => s.health);
  const engine = useChat((s) => s.settings.engine);
  const lang = useChat((s) => s.settings.lang);
  const numCtx = useChat((s) => s.settings.numCtx);
  const chatModel = useChat((s) => s.settings.chatModel);
  const skillList = useChat((s) => s.skills);
  const models = useChat((s) => s.models);
  const [err, setErr] = useState("");
  const [storyHint, setStoryHint] = useState("");
  const [showSysTpl, setShowSysTpl] = useState(false);
  const [loadingDefault, setLoadingDefault] = useState(false);

  // 用頂列下拉選的模型（settings.chatModel）。以前會優先用聊天頁「目前對話」的模型，
  // 導致在這裡換了模型、生成分鏡卻還是用聊天對話的那個。
  const model = chatModel;
  const s = c.settings;

  const loadDefaultSystem = async () => {
    setLoadingDefault(true);
    try {
      c.set({ systemBase: await fetchComicSystemDefault() });
    } catch {
      /* 取不到就維持原樣 */
    } finally {
      setLoadingDefault(false);
    }
  };

  // 分鏡技能（這份漫畫自己的選擇）：只列說明型技能——工具型（有 tools.json）在這裡沒有工具可用，
  // 後端也不會帶它們。已不存在或用不到的技能，勾選時順手剔除。
  const usableSkills = skillList.filter((sk) => !sk.has_tools);
  const skillChars = usableSkills
    .filter((sk) => c.skills.includes(sk.slug))
    .reduce((n, sk) => n + (sk.prompt_chars || 0), 0);
  const toggleSkill = (slug) => {
    const known = c.skills.filter((x) => usableSkills.some((sk) => sk.slug === x));
    c.set({
      skills: known.includes(slug) ? known.filter((x) => x !== slug) : [...known, slug],
    });
  };

  // 先寫故事：沒有故事就照劇情大綱寫，有故事就照意見改寫（沒給意見＝重寫一版）
  const doWriteStory = async () => {
    setErr("");
    if (!c.premise.trim() && !c.story.trim()) {
      setErr(ct("needPremise"));
      return;
    }
    try {
      await c.writeStory({ engine, model, lang, numCtx, instruction: storyHint });
      setStoryHint("");
    } catch (e) {
      setErr(e.message || ct("storyFailed"));
    }
  };

  // 再依故事分鏡
  const doStoryboard = async () => {
    setErr("");
    if (!c.story.trim()) {
      setErr(ct("needStory"));
      return;
    }
    try {
      await c.generateStoryboard({ engine, model, lang, numCtx });
    } catch (e) {
      setErr(e.message || ct("storyboardFailed"));
    }
  };

  // 看圖檢查能選的模型：CLI 引擎都能看圖；Ollama / Strata 只列支援圖片的
  const visionModels = models.filter((m) => m.supports_vision);
  const busy = c.storyWriting || c.storyboarding;

  return (
    <div className="space-y-4 p-3">
      {/* 這份作品已在別處刪除：不會自動存（不建回來），本機修改留著讓使用者決定 */}
      {c.remoteGone && (
        <div
          data-testid="remote-gone"
          className="space-y-2 rounded-lg border border-red-700/60 bg-red-950/40 p-2.5 text-xs text-red-200"
        >
          <div className="flex items-start gap-1.5">
            <AlertCircle size={14} className="mt-0.5 shrink-0" />
            <span className="leading-relaxed">{ct("remoteGone")}</span>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => c.keepAsNewProject()}
              className="rounded-md bg-red-700 px-2.5 py-1 text-xs text-white hover:bg-red-600"
            >
              {ct("keepAsNew")}
            </button>
            <button
              onClick={() => {
                if (window.confirm(ct("discardGoneConfirm"))) c.newProject({ discard: true });
              }}
              className="rounded-md border border-red-700/60 px-2.5 py-1 text-xs text-red-200 hover:bg-red-900/40"
            >
              {ct("discardGone")}
            </button>
          </div>
        </div>
      )}
      {/* 標題 + 劇情 */}
      <div className="space-y-2">
        <Labeled label={ct("pageTitle")}>
          <input
            value={c.title}
            onChange={(e) => c.set({ title: e.target.value })}
            placeholder={ct("pageTitlePh")}
            className={inputCls}
          />
        </Labeled>
        <Labeled label={ct("premise")}>
          <textarea
            value={c.premise}
            onChange={(e) => c.set({ premise: e.target.value })}
            placeholder={ct("premisePh")}
            rows={4}
            className={`${inputCls} resize-y`}
          />
        </Labeled>
        <Labeled label={ct("systemPrompt")}>
          <textarea
            value={c.systemPrompt}
            onChange={(e) => c.set({ systemPrompt: e.target.value })}
            placeholder={ct("systemPromptPh")}
            rows={2}
            className={`${inputCls} resize-y`}
          />
        </Labeled>

        {/* 進階：可編輯的 system 範本（覆寫內建） */}
        <div className="rounded-md border border-ink-700">
          <button
            onClick={() => setShowSysTpl((v) => !v)}
            className="flex w-full items-center gap-1.5 px-2 py-1.5 text-xs text-gray-300"
          >
            {showSysTpl ? (
              <ChevronDown size={14} />
            ) : (
              <ChevronRight size={14} />
            )}
            <span className="flex-1 text-left">{ct("systemTemplate")}</span>
            <span
              className={`text-[10px] ${
                c.systemBase.trim() ? "text-amber-300" : "text-gray-500"
              }`}
            >
              {c.systemBase.trim() ? ct("usingCustom") : ct("usingDefault")}
            </span>
          </button>
          {showSysTpl && (
            <div className="space-y-1.5 border-t border-ink-700 p-2">
              <div className="flex gap-1.5">
                <button
                  onClick={loadDefaultSystem}
                  disabled={loadingDefault}
                  className="flex items-center gap-1 rounded-md border border-ink-600 px-2 py-1 text-[11px] text-gray-300 hover:bg-ink-750 disabled:opacity-50"
                >
                  {loadingDefault && (
                    <Loader2 size={12} className="animate-spin" />
                  )}
                  {ct("loadDefault")}
                </button>
                <button
                  onClick={() => c.set({ systemBase: "" })}
                  disabled={!c.systemBase.trim()}
                  className="rounded-md border border-ink-600 px-2 py-1 text-[11px] text-gray-300 hover:bg-ink-750 disabled:opacity-40"
                >
                  {ct("resetDefault")}
                </button>
              </div>
              <textarea
                value={c.systemBase}
                onChange={(e) => c.set({ systemBase: e.target.value })}
                placeholder={ct("loadDefault") + " →"}
                rows={8}
                className={`${inputCls} resize-y font-mono text-[11px] leading-relaxed`}
              />
              <p className="text-[10px] leading-snug text-gray-500">
                {ct("systemTemplateHint")}
              </p>
            </div>
          )}
        </div>
        <div className="grid grid-cols-2 gap-2">
          <Labeled label={ct("panelCount")}>
            <input
              type="number"
              min={1}
              max={16}
              value={c.panelCount}
              onChange={(e) =>
                c.set({
                  panelCount: Math.max(1, Math.min(16, Number(e.target.value) || 1)),
                })
              }
              className={inputCls}
            />
          </Labeled>
          <Labeled label={ct("columns")}>
            <input
              type="number"
              min={1}
              max={5}
              value={c.layout.columns}
              onChange={(e) =>
                c.setLayout({
                  columns: Math.max(1, Math.min(5, Number(e.target.value) || 1)),
                })
              }
              className={inputCls}
            />
          </Labeled>
        </div>
      </div>

      {/* 分鏡技能 + 提示詞格式 */}
      <div className="space-y-2 rounded-lg border border-ink-700 bg-ink-850 p-2">
        <div>
          <span className="mb-1 block text-xs font-medium text-gray-400">{ct("skillsLabel")}</span>
          {usableSkills.length ? (
            <div className="flex flex-wrap gap-1">
              {usableSkills.map((sk) => {
                const on = c.skills.includes(sk.slug);
                return (
                  <button
                    key={sk.slug}
                    onClick={() => toggleSkill(sk.slug)}
                    title={sk.description}
                    aria-pressed={on}
                    data-testid={`comic-skill-${sk.slug}`}
                    className={`rounded-full border px-2 py-0.5 text-[11px] transition ${
                      on
                        ? "border-indigo-500/70 bg-indigo-600/25 text-indigo-200"
                        : "border-ink-600 text-gray-400 hover:bg-ink-750"
                    }`}
                  >
                    {sk.name}
                    {sk.prompt_chars ? (
                      <span className="ml-1 tabular-nums opacity-60">
                        {(sk.prompt_chars / 1000).toFixed(1)}k
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="text-[11px] text-gray-500">{ct("skillsNone")}</p>
          )}
          {skillChars > 0 && (
            <p
              data-testid="skills-cost"
              className={`mt-1 text-[10px] leading-snug ${skillChars > 20000 ? "text-amber-300" : "text-gray-400"}`}
            >
              {ct("skillsCost", { chars: skillChars.toLocaleString(), tokens: Math.round(skillChars / 3).toLocaleString() })}
            </p>
          )}
          <p className="mt-1 text-[10px] leading-snug text-gray-500">{ct("skillsHint")}</p>
        </div>
        <Labeled label={ct("promptMode")}>
          <select
            value={c.promptMode}
            onChange={(e) => c.set({ promptMode: e.target.value })}
            data-testid="prompt-mode"
            className={inputCls}
          >
            <option value="auto">{ct("promptModeAuto")}</option>
            <option value="tags">{ct("promptModeTags")}</option>
            <option value="sentences">{ct("promptModeSentences")}</option>
          </select>
        </Labeled>
        <p className="text-[10px] leading-snug text-gray-500">{ct("promptModeHint")}</p>
      </div>

      {(engine === "ollama" || engine === "strata") && (
              <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-ink-700 bg-ink-850 px-2 py-1.5">
                <input
                  type="checkbox"
                  checked={!!c.think}
                  onChange={(e) => c.set({ think: e.target.checked })}
                  className="mt-0.5 shrink-0 accent-emerald-500"
                />
                <span className="min-w-0 text-xs">
                  <span className="text-gray-200">{ct("thinkLabel")}</span>
                  <span className="mt-0.5 block leading-relaxed text-gray-500">{ct("thinkHint")}</span>
                </span>
              </label>
            )}
      {/* 故事：先依劇情大綱寫故事（可改、可要求改寫），再依故事分鏡 */}
      <section className="space-y-2 rounded-lg border border-ink-700 bg-ink-850 p-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-gray-400">{ct("storyLabel")}</span>
          {c.story.trim() && (
            <span className="text-[10px] tabular-nums text-gray-500">
              {ct("storyChars", { n: c.story.trim().length })}
            </span>
          )}
        </div>
        <textarea
          value={c.story}
          onChange={(e) => c.set({ story: e.target.value })}
          placeholder={ct("storyPh")}
          rows={c.story.trim() ? 9 : 3}
          data-testid="comic-story"
          className={`${inputCls} resize-y leading-relaxed`}
        />
        {c.story.trim() && (
          <input
            value={storyHint}
            onChange={(e) => setStoryHint(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing && !busy) doWriteStory();
            }}
            placeholder={ct("storyInstructionPh")}
            data-testid="story-instruction"
            className={inputCls}
          />
        )}
        <button
          onClick={doWriteStory}
          disabled={busy || (!c.premise.trim() && !c.story.trim())}
          data-testid="write-story"
          className="flex w-full items-center justify-center gap-2 rounded-lg border border-indigo-500/60 py-1.5 text-sm text-indigo-200 hover:bg-indigo-600/20 disabled:cursor-not-allowed disabled:border-ink-700 disabled:text-gray-500"
        >
          {c.storyWriting ? (
            <>
              <Loader2 size={15} className="animate-spin" /> {ct("storyWriting")}
            </>
          ) : (
            <>
              <PenLine size={15} /> {c.story.trim() ? ct("rewriteStory") : ct("writeStory")} · {engine}
            </>
          )}
        </button>
        <p className="text-[10px] leading-snug text-gray-500">{ct("storyHint")}</p>
      </section>
      <button
        onClick={doStoryboard}
        disabled={busy || !c.story.trim()}
        data-testid="gen-storyboard"
        className="flex w-full items-center justify-center gap-2 rounded-lg bg-indigo-600 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:bg-ink-700 disabled:text-gray-500"
      >
        {c.storyboarding ? (
          <>
            <Loader2 size={16} className="animate-spin" /> {ct("storyboarding")}
          </>
        ) : (
          <>
            <Wand2 size={16} /> {ct("genFromStory")} · {engine}
          </>
        )}
      </button>
      {err && (
        <div className="flex items-start gap-1.5 rounded-md bg-red-950/50 px-2 py-1.5 text-xs text-red-300">
          <AlertCircle size={14} className="mt-0.5 shrink-0" />
          <span>{err}</span>
        </div>
      )}
      {/* 後端提醒：例如思考模式沒給出答案、已自動改用不思考 */}
      {c.notices.map((n, i) => (
        <div
          key={i}
          data-testid="notice"
          className="flex items-start gap-1.5 rounded-md border border-amber-700/60 bg-amber-900/20 px-2 py-1.5 text-xs text-amber-200"
        >
          <AlertCircle size={14} className="mt-0.5 shrink-0" />
          <span className="min-w-0 flex-1 leading-relaxed">{noticeText(n, ct)}</span>
          <button
            onClick={() => c.set({ notices: c.notices.filter((_, j) => j !== i) })}
            className="shrink-0 text-amber-400 hover:text-amber-200"
            title="✕"
          >
            ✕
          </button>
        </div>
      ))}

      {/* 分鏡版本歷史 */}
      <VersionList />

      {/* 角色卡 */}
      <section>
        <h3 className="mb-1 text-sm font-semibold text-gray-200">{ct("cast")}</h3>
        <p className="mb-2 text-[11px] leading-snug text-gray-500">{ct("castHint")}</p>
        <CharacterCast />
      </section>

      {/* 畫風 / negative */}
      <section className="space-y-2">
        <Labeled label={ct("artStyle")}>
          <textarea
            value={c.style}
            onChange={(e) => c.set({ style: e.target.value })}
            placeholder={ct("artStylePh")}
            rows={3}
            className={`${inputCls} min-h-[4.5rem] resize-y font-mono text-xs leading-relaxed`}
          />
        </Labeled>
        <Labeled label={ct("negativePrompt")}>
          <textarea
            value={c.negative}
            onChange={(e) => c.set({ negative: e.target.value })}
            placeholder={ct("negativePh")}
            rows={3}
            className={`${inputCls} min-h-[4.5rem] resize-y font-mono text-xs leading-relaxed`}
          />
        </Labeled>
      </section>

      {/* 出圖設定 */}
      <section className="space-y-2">
        <h3 className="text-sm font-semibold text-gray-200">{ct("imageSettings")}</h3>
        <Labeled label={ct("sdCheckpoint")}>
          <select
            value={s.sd_model_checkpoint}
            onChange={(e) => c.setSettings({ sd_model_checkpoint: e.target.value })}
            className={inputCls}
          >
            <option value="">{ct("useCurrentA1111")}</option>
            {s.sd_model_checkpoint &&
              !sdModels.some((m) => m.model_name === s.sd_model_checkpoint) && (
                <option value={s.sd_model_checkpoint}>
                  {s.sd_model_checkpoint}
                </option>
              )}
            {sdModels.map((m) => (
              <option key={m.model_name} value={m.model_name}>
                {m.model_name}
              </option>
            ))}
          </select>
        </Labeled>
        <ModulePicker
          testId="comic-sd-modules"
          compact
          value={s.sd_modules}
          onChange={(v) => c.setSettings({ sd_modules: v })}
        />
        <div className="grid grid-cols-2 gap-2">
          <Labeled label={ct("width")}>
            <input
              type="number"
              step={64}
              value={s.width}
              onChange={(e) => c.setSettings({ width: Number(e.target.value) || 0 })}
              className={inputCls}
            />
          </Labeled>
          <Labeled label={ct("height")}>
            <input
              type="number"
              step={64}
              value={s.height}
              onChange={(e) => c.setSettings({ height: Number(e.target.value) || 0 })}
              className={inputCls}
            />
          </Labeled>
          <Labeled label={ct("steps")}>
            <input
              type="number"
              value={s.steps}
              onChange={(e) => c.setSettings({ steps: Number(e.target.value) || 0 })}
              className={inputCls}
            />
          </Labeled>
          <Labeled label={ct("cfg")}>
            <input
              type="number"
              step={0.5}
              value={s.cfg_scale}
              onChange={(e) =>
                c.setSettings({ cfg_scale: Number(e.target.value) || 0 })
              }
              className={inputCls}
            />
          </Labeled>
        </div>
        <Labeled label={ct("sampler")}>
          <select
            value={s.sampler_name}
            onChange={(e) => c.setSettings({ sampler_name: e.target.value })}
            className={inputCls}
          >
            {!samplers.includes(s.sampler_name) && (
              <option value={s.sampler_name}>{s.sampler_name}</option>
            )}
            {samplers.map((sm) => (
              <option key={sm} value={sm}>
                {sm}
              </option>
            ))}
          </select>
        </Labeled>
        <div className="flex items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-gray-300">
            <input
              type="checkbox"
              checked={s.lockSeed}
              onChange={(e) => c.setSettings({ lockSeed: e.target.checked })}
              className="accent-emerald-500"
            />
            {ct("lockSeed")}
          </label>
          <input
            type="number"
            value={s.seed}
            disabled={!s.lockSeed}
            onChange={(e) => c.setSettings({ seed: Number(e.target.value) })}
            title={ct("seed")}
            className={`${inputCls} flex-1 disabled:opacity-50`}
          />
        </div>
        <p className="text-[10px] leading-snug text-gray-500">
          {s.lockSeed ? ct("seedLockedHint") : ct("seedRandomHint")}
        </p>
        <Labeled label={ct("checkModel")}>
          <select
            value={visionModels.some((m) => m.name === s.checkModel) ? s.checkModel : ""}
            onChange={(e) => c.setSettings({ checkModel: e.target.value })}
            data-testid="check-model"
            className={inputCls}
          >
            <option value="">{ct("checkModelAuto")}</option>
            {visionModels.map((m) => (
              <option key={m.name} value={m.name} title={m.name}>
                {modelLabel(m)}
              </option>
            ))}
          </select>
        </Labeled>
        <p className="text-[10px] leading-snug text-gray-500">
          {visionModels.length ? ct("checkModelHint") : ct("checkModelNone")}
        </p>
      </section>

      {/* 動作 */}
      <section className="space-y-2 border-t border-ink-700 pt-3">
        {!health.a1111 && (
          <div className="space-y-0.5 text-xs text-amber-400">
            <div className="flex items-center gap-1.5">
              <AlertCircle size={14} className="shrink-0" /> {ct("a1111Offline")}
            </div>
            {health.a1111_detail && (
              <p className="break-words text-[11px] text-amber-300/80">{health.a1111_detail}</p>
            )}
          </div>
        )}
        <button
          onClick={c.generateAll}
          disabled={!c.panels.length || !!c.genProgress || !health.a1111}
          className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 py-2 text-sm font-medium text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:bg-ink-700 disabled:text-gray-500"
        >
          {c.genProgress ? (
            <>
              <Loader2 size={16} className="animate-spin" />
              {ct("panelsDone", {
                done: c.genProgress.done,
                total: c.genProgress.total,
              })}
            </>
          ) : (
            <>
              <Images size={16} /> {ct("genAll")}
            </>
          )}
        </button>
        <div className="flex gap-2">
          <button
            onClick={c.addPanel}
            className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-ink-600 py-1.5 text-xs text-gray-300 hover:bg-ink-750"
          >
            <Plus size={14} /> {ct("addPanel")}
          </button>
          <button
            onClick={() => {
              if (window.confirm(ct("confirmReset"))) c.reset();
            }}
            className="flex items-center justify-center gap-1.5 rounded-lg border border-ink-600 px-3 py-1.5 text-xs text-gray-400 hover:bg-ink-750 hover:text-red-400"
          >
            <Trash2 size={14} /> {ct("reset")}
          </button>
        </div>
      </section>
    </div>
  );
}
