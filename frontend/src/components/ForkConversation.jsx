import { useState } from "react";
import { GitFork, Loader2 } from "lucide-react";
import { useChat, activeChatModel } from "../store/chat";
import { useT } from "../i18n";

export default function ForkConversation({ msgId }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button title={t("forkChat")} onClick={() => setOpen(true)}
        className="flex items-center gap-1 text-xs text-gray-500 hover:text-emerald-300">
        <GitFork size={13} /> {t("forkChat")}
      </button>
      {open && <ForkDialog msgId={msgId} close={() => setOpen(false)} />}
    </>
  );
}

export function ForkDialog({ msgId, close }) {
  const t = useT();
  const models = useChat((s) => s.models);
  const fork = useChat((s) => s.forkConversation);
  const [opts, setOpts] = useState(() => {
    const s = useChat.getState();
    const c = s.currentConversation();
    return { model: activeChatModel(s, c), title: `${c.title} · ${t("forkChat")}`, summary: false,
      uploads: true, generated: true, prompts: true, skills: true, system: true, imageSettings: true };
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const field = "w-full rounded-lg border border-ink-600 bg-ink-900 p-2";
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      await fork(msgId, opts);
      close();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4">
      <form role="dialog" aria-label={t("forkChat")} onSubmit={submit}
        className="max-h-full w-full max-w-md space-y-4 overflow-y-auto rounded-2xl border border-ink-600 bg-ink-850 p-5 text-sm text-gray-200 shadow-xl">
        <h2 className="text-base font-semibold">{t("forkChat")}</h2>
        <p className="text-gray-400">{t("forkHint")}</p>
        <input className={field} aria-label={t("forkChat")} value={opts.title}
          onChange={(e) => setOpts({ ...opts, title: e.target.value })} />
        <select className={field} value={opts.model} onChange={(e) => setOpts({ ...opts, model: e.target.value })}>
          {models.map(({ name }) => <option key={name}>{name}</option>)}
        </select>
        <div className="space-y-2">
          {Object.entries({ summary: "forkSummary", uploads: "forkUploads", generated: "forkImages", prompts: "forkPrompts",
            system: "systemPrompt", skills: "skills", imageSettings: "forkSettings" }).map(([key, label]) => (
            <label key={key} className="flex items-center gap-2 has-[:disabled]:opacity-40">
              <input type="checkbox" checked={opts[key]} className="accent-emerald-500"
                disabled={(opts.summary && ["uploads", "generated", "prompts"].includes(key)) || (key === "prompts" && !opts.generated)}
                onChange={(e) => setOpts({ ...opts, [key]: e.target.checked })} />
              {t(label)}
            </label>
          ))}
        </div>
        {error && <p role="alert" className="text-red-300">{error}</p>}
        <div className="flex justify-end gap-3">
          <button type="button" disabled={busy} onClick={close}>{t("cancel")}</button>
          <button disabled={busy || (opts.summary && !opts.model)}
            className="flex items-center gap-1 rounded-lg bg-emerald-600 px-4 py-2 disabled:opacity-50">
            {busy && <Loader2 className="animate-spin" size={14} />}{t("forkChat")}
          </button>
        </div>
      </form>
    </div>
  );
}
