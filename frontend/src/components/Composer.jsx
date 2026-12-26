import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowUp, Square, ImagePlus, X, FileText, Users, Layers, AlertTriangle, ChevronUp, ChevronDown, Pencil, Play } from "lucide-react";
import { useChat, sessionFor } from "../store/chat";
import { useT } from "../i18n";
import PngInfoModal from "./PngInfoModal";
import CharacterPicker from "./CharacterPicker";
import LoraPicker from "./LoraPicker";
import { fileToDataUrl, readAsDataUrl } from "../lib/image";

// 原圖位元組（不重壓，保留 PNG metadata 給 PNG Info 用）。過大則不保留以省記憶體。
const MAX_ORIGINAL = 12 * 1024 * 1024; // 12MB

export default function Composer() {
  const t = useT();
  const id = useChat((s) => s.currentId);
  const { run, queue, text, attachments, sending, inputError, composerDraft, composerInsert } = useChat((s) => sessionFor(s));
  const streaming = !!run;
  const compacting = useChat((s) => s.compacting === id && !!id);
  const question = useChat((s) => s.currentConversation()?.messages?.find((m) => m.id === run?.msgId)?.question);
  const setText = (value) => useChat.getState()._local(id, (s) => ({
    text: typeof value === "function" ? value(s.text) : value,
  }));
  const queueMessage = useChat((s) => s.queueMessage);
  const submitInput = useChat((s) => s.submitInput);
  const sendKey = useChat((s) => s.settings.sendKey); // enter | shiftEnter（設定頁可改）
  const sendMessage = useChat((s) => s.sendMessage);
  const stopStreaming = useChat((s) => s.stopStreaming);
  const addAttachment = useChat((s) => s.addAttachment);
  const removeAttachment = useChat((s) => s.removeAttachment);
  const setComposerDraft = useChat((s) => s.setComposerDraft);
  const insertComposer = useChat((s) => s.insertComposer);
  const generateCharacter = useChat((s) => s.generateCharacter);
  const generateLora = useChat((s) => s.generateLora);
  const syncNotice = useChat((s) => sessionFor(s).syncNotice); // 存檔沒存成功（對話在別處刪了 / 一直衝突）
  const taRef = useRef(null);
  const fileRef = useRef(null);
  const [pngFor, setPngFor] = useState(null); // 正在看 PNG Info 的附件原圖
  const [charOpen, setCharOpen] = useState(false); // 角色搜尋器
  const [loraOpen, setLoraOpen] = useState(false); // LoRA 搜尋器

  // 調整輸入框高度（內容變動後）
  const resizeTextarea = () => {
    const el = taRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 200) + "px";
  };

  // 把角色接到目前輸入內容後面（自動補逗號）；有完整提示詞就帶入完整的
  const insertTag = (c) => {
    const piece = (typeof c === "object" ? c?.prompt?.trim() || c?.tag : c) || "";
    setText((prev) => {
      const base = prev.trim().replace(/[,，\s]*$/, "");
      return base ? `${base}, ${piece}` : piece;
    });
    requestAnimationFrame(() => {
      taRef.current?.focus();
      resizeTextarea();
    });
  };

  // 外部（如「套用歷史」）要帶入輸入框的草稿：填入後清回 null，並聚焦／調整高度
  useEffect(() => {
    if (composerDraft == null) return;
    setText(composerDraft);
    setComposerDraft(null);
    requestAnimationFrame(() => {
      const el = taRef.current;
      if (!el) return;
      el.focus();
      el.style.height = "auto";
      el.style.height = Math.min(el.scrollHeight, 200) + "px";
      el.setSelectionRange(el.value.length, el.value.length);
    });
  }, [composerDraft, setComposerDraft]);

  // 外部（如 LoRA 瀏覽器）要「附加」的片段：沿用 insertTag 的接逗號邏輯，取用後清回 null
  useEffect(() => {
    if (composerInsert == null) return;
    insertTag(composerInsert);
    insertComposer(null);
  }, [composerInsert, insertComposer]);

  useLayoutEffect(resizeTextarea, [id, text]);
  const hasContent = !!text.trim() || attachments.length > 0;
  const canQueue = hasContent && !(attachments.length && /^\/(image|workflow)(\s|$)/.test(text.trim()));
  const submit = () => {
    if (!hasContent || compacting || sending || !id) return;
    const content = text.trim() || t("seeThisImage");
    if (question) {
      if (!attachments.length) submitInput(content, question.id);
      return;
    }
    if (streaming || queue.length) {
      if (canQueue) queueMessage(content);
    } else {
      sendMessage(content);
      setText("");
    }
    if (taRef.current) taRef.current.style.height = "auto";
  };

  const onKeyDown = (e) => {
    if (e.key !== "Enter") return;
    // 輸入法選字中的 Enter（isComposing / keyCode 229）只是確定字詞，不送出
    if (e.nativeEvent?.isComposing || e.keyCode === 229) return;
    // 預設 Enter 送出、Shift+Enter 換行；設定改成 shiftEnter 則相反
    const wantsShift = sendKey === "shiftEnter";
    if (e.shiftKey === wantsShift && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      submit();
    }
  };

  const onInput = (e) => {
    setText(e.target.value);
    const el = e.target;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 200) + "px";
  };

  // 縮圖（持久化/vision）+ 原圖（PNG Info）一起加進附件
  const attachFile = async (f) => {
    const downscaled = await readAsDataUrl(f);
    const original = f.size <= MAX_ORIGINAL ? await fileToDataUrl(f) : null;
    addAttachment(downscaled, original, id);
  };

  const onPickFiles = async (e) => {
    const files = [...(e.target.files || [])].filter((f) =>
      f.type.startsWith("image/")
    );
    for (const f of files) await attachFile(f);
    e.target.value = "";
  };

  const onPaste = async (e) => {
    const imgs = [...e.clipboardData.items].filter((i) =>
      i.type.startsWith("image/")
    );
    if (imgs.length) {
      e.preventDefault();
      for (const i of imgs) await attachFile(i.getAsFile());
    }
  };

  return (
    <div className="px-4 pb-4">
      <div className="mx-auto w-full max-w-3xl">
        {inputError && <p role="alert" className="mb-2 text-sm text-red-300">{inputError}</p>}
        {!!queue.length && <QueueList queue={queue} id={id} paused={!streaming && !compacting} />}
        {question && (
          <div className="mb-2 max-h-[25vh] space-y-2 overflow-auto rounded-xl border border-amber-600/40 bg-amber-600/10 p-3 text-sm">
            <div className="whitespace-pre-wrap break-words text-amber-100">{question.text}</div>
            <div className="flex flex-wrap gap-2">
              {question.options.map((option, i) => (
                <button key={i} disabled={sending} onClick={() => submitInput(option, question.id)}
                  className="rounded-lg border border-amber-500/40 px-3 py-1 hover:bg-amber-600/20">{option}</button>
              ))}
            </div>
            {!!attachments.length && <p className="text-xs text-amber-200">{t("answerTextOnly")}</p>}
          </div>
        )}
        {streaming && (
          <div className="mb-1 flex flex-wrap items-center justify-end gap-2 text-xs">
            {run.kind === "chat" && !question &&
              <button onClick={() => submitInput(text)} disabled={!text.trim() || !!attachments.length || sending}
                title={t("steerHint")} className="rounded-lg border border-sky-500/40 px-3 py-1.5 text-sky-300 disabled:opacity-50">
                {t("steer")}
              </button>}
            <button onClick={() => queueMessage(text.trim() || t("seeThisImage"))} disabled={!canQueue || sending}
              className="rounded-lg bg-ink-700 px-3 py-1.5 disabled:opacity-50">{t("enqueue")}</button>
          </div>
        )}
        {syncNotice && (
          <div
            data-testid="sync-notice"
            className="mb-2 flex items-start gap-2 rounded-lg border border-amber-600/40 bg-amber-600/10 px-3 py-2 text-xs text-amber-200"
          >
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <span className="flex-1">
              {syncNotice.kind === "deleted"
                ? t("syncDeleted", { title: syncNotice.title || t("newChat") })
                : syncNotice.kind === "busy"
                  ? t("syncBusy")
                  : t("syncFailed")}
            </span>
            <button
              onClick={() => useChat.getState()._local(id, { syncNotice: null })}
              title={t("syncDismiss")}
              className="shrink-0 text-amber-300/80 hover:text-amber-100"
            >
              <X size={14} />
            </button>
          </div>
        )}
        {/* 附件縮圖 */}
        {attachments.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {attachments.map((a) => (
              <div
                key={a.id}
                className="group relative h-16 w-16 overflow-hidden rounded-lg border border-ink-600"
              >
                <img
                  src={a.dataUrl}
                  alt="attachment"
                  className="h-full w-full object-cover"
                />
                <button
                  onClick={() => removeAttachment(a.id)}
                  className="absolute right-0.5 top-0.5 rounded-full bg-black/70 p-0.5 text-white opacity-0 group-hover:opacity-100"
                  title={t("removeAttachment")}
                >
                  <X size={12} />
                </button>
                <button
                  onClick={() => setPngFor(a.original || a.dataUrl)}
                  className="absolute bottom-0.5 right-0.5 rounded-full bg-black/70 p-0.5 text-white opacity-0 group-hover:opacity-100"
                  title={t("pngInfo")}
                >
                  <FileText size={12} />
                </button>
              </div>
            ))}
          </div>
        )}

        <div className="flex items-end gap-2 rounded-2xl border border-ink-600 bg-ink-800 px-2 py-2 focus-within:border-ink-500">
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            multiple
            hidden
            onChange={onPickFiles}
          />
          <button
            onClick={() => fileRef.current?.click()}
            title={t("attachHint")}
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-gray-400 hover:bg-ink-700 hover:text-gray-200"
          >
            <ImagePlus size={18} />
          </button>
          <button
            onClick={() => setCharOpen(true)}
            title={t("characters")}
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-gray-400 hover:bg-ink-700 hover:text-gray-200"
          >
            <Users size={18} />
          </button>
          <button
            onClick={() => setLoraOpen(true)}
            title={t("loras")}
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-gray-400 hover:bg-ink-700 hover:text-gray-200"
          >
            <Layers size={18} />
          </button>
          <textarea
            ref={taRef}
            value={text}
            onChange={onInput}
            onKeyDown={onKeyDown}
            onPaste={onPaste}
            rows={1}
            placeholder={t(question ? "answerHere" : streaming ? "queueHint" : "composerPlaceholder")}
            className="min-w-0 max-h-[200px] flex-1 resize-none bg-transparent py-1.5 text-[0.95rem] outline-none placeholder:text-gray-500"
          />
          {streaming && (
            <button
              disabled={run.kind === "starting"}
              onClick={stopStreaming}
              title={t("stop")}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-red-600 text-white hover:bg-red-500"
            >
              <Square size={16} fill="currentColor" />
            </button>
          )}
          {(!streaming || question) && (
            <button
              onClick={submit}
              disabled={!hasContent || sending || compacting || !id || (question && !!attachments.length)}
              title={t(question ? "answerHere" : queue.length ? "enqueue" : "send")}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-emerald-600 text-white enabled:hover:bg-emerald-500 disabled:cursor-not-allowed disabled:bg-ink-600 disabled:text-gray-500"
            >
              <ArrowUp size={18} />
            </button>
          )}
        </div>
        <p className="mt-1.5 px-1 text-center text-xs text-gray-600">
          {t("composerFooter")}
        </p>
      </div>

      {pngFor && (
        <PngInfoModal image={pngFor} onClose={() => setPngFor(null)} />
      )}

      {charOpen && (
        <CharacterPicker
          streaming={streaming}
          onInsert={insertTag}
          onGenerate={(c) => {
            generateCharacter(c);
            setCharOpen(false);
          }}
          onClose={() => setCharOpen(false)}
        />
      )}

      {loraOpen && (
        <LoraPicker
          streaming={streaming}
          onInsert={insertTag}
          onGenerate={(c) => {
            generateLora(c);
            setLoraOpen(false);
          }}
          onClose={() => setLoraOpen(false)}
        />
      )}
    </div>
  );
}

function QueueList({ queue, id, paused }) {
  const t = useT();
  const edit = useChat((s) => s.editQueue);
  const runNext = useChat((s) => s.runNext);
  return (
    <div className="mb-2 max-h-[18vh] overflow-auto rounded-lg border border-ink-600 bg-ink-850 p-2 text-xs">
      <div className="flex items-center justify-between gap-1 text-gray-400">
        {t("queued")} · {queue.length}
        {paused && <button onClick={() => runNext(id)} title={t("resumeQueue")} className="flex gap-1 text-emerald-300">
          <Play size={13} />{t("resumeQueue")}
        </button>}
      </div>
      {queue.map((item, i) => (
        <div key={item.id} className="flex items-center gap-2 py-1">
          <span className="min-w-0 flex-1 truncate" title={[item.request?.model, item.text].filter(Boolean).join(" · ")}>{i + 1}. {item.text}</span>
          {!!item.attachments.length && <span>+{item.attachments.length}</span>}
          <button disabled={!i} title={t("moveUp")} onClick={() => edit(i, i - 1)} className="disabled:opacity-30"><ChevronUp size={15} /></button>
          <button disabled={i === queue.length - 1} title={t("moveDown")} onClick={() => edit(i, i + 1)} className="disabled:opacity-30"><ChevronDown size={15} /></button>
          <button title={t("skillEdit")} onClick={() => {
            const next = window.prompt(t("skillEdit"), item.text);
            if (next?.trim()) edit(i, next);
          }}><Pencil size={14} /></button>
          <button title={t("cancel")} onClick={() => edit(i, null)}><X size={15} /></button>
        </div>
      ))}
    </div>
  );
}
