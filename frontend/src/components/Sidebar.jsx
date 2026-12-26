import { Plus, MessageSquare, Trash2, PanelLeftClose, Brain, Loader2, Wrench, MessageCircleQuestion, CircleCheck, CircleAlert, Images, Globe } from "lucide-react";
import { useChat } from "../store/chat";
import { useT } from "../i18n";

// 視窗 < md (768px) 視為行動裝置：此時側欄為覆蓋式抽屜，選擇對話後自動關閉。
const isMobile = () =>
  typeof window !== "undefined" &&
  window.matchMedia("(max-width: 767px)").matches;

export default function Sidebar({ open, onClose }) {
  const t = useT();
  const conversations = useChat((s) => s.conversations);
  const currentId = useChat((s) => s.currentId);
  const createConversation = useChat((s) => s.createConversation);
  const selectConversation = useChat((s) => s.selectConversation);
  const deleteConversation = useChat((s) => s.deleteConversation);

  const closeIfMobile = () => {
    if (isMobile()) onClose();
  };

  const onNewChat = () => {
    createConversation();
    closeIfMobile();
  };
  const onSelect = (id) => {
    selectConversation(id);
    closeIfMobile();
  };

  return (
    <>
      {/* 行動裝置抽屜開啟時的半透明背景，點擊關閉 */}
      {open && (
        <div
          onClick={onClose}
          className="fixed inset-0 z-30 bg-black/50 md:hidden"
        />
      )}

      <aside
        className={`fixed inset-y-0 left-0 z-40 flex h-full w-72 max-w-[80vw] shrink-0 transform flex-col border-r border-ink-700 bg-ink-850 transition-transform duration-200 md:w-64 md:max-w-none md:transition-none ${
          open
            ? "translate-x-0 md:static md:translate-x-0"
            : "-translate-x-full md:hidden"
        }`}
      >
        <div className="flex items-center gap-2 p-3">
          <button
            onClick={onNewChat}
            className="flex flex-1 items-center gap-2 rounded-lg border border-ink-600 px-3 py-2 text-sm hover:bg-ink-750"
          >
            <Plus size={16} /> {t("newChat")}
          </button>
          <button
            onClick={onClose}
            title={t("sidebar")}
            className="rounded-lg p-2 text-gray-400 hover:bg-ink-750"
          >
            <PanelLeftClose size={18} />
          </button>
        </div>

        <div className="flex-1 space-y-1 overflow-y-auto px-2 pb-2">
          {conversations.map((c) => (
            <div
              key={c.id}
              onClick={() => onSelect(c.id)}
              className={`group flex cursor-pointer items-center gap-2 rounded-lg px-3 py-2 text-sm ${
                c.id === currentId ? "bg-ink-700" : "hover:bg-ink-750"
              }`}
            >
              <ConversationStatus convo={c} />
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  deleteConversation(c.id);
                }}
                className="shrink-0 text-gray-500 opacity-0 hover:text-red-400 group-hover:opacity-100 max-md:opacity-100"
                title={t("deleteChat")}
              >
                <Trash2 size={15} />
              </button>
            </div>
          ))}
        </div>

        <div className="border-t border-ink-700 p-3 text-xs text-gray-500">
          Chat · Ollama · A1111
        </div>
      </aside>
    </>
  );
}

function ConversationStatus({ convo }) {
  const t = useT();
  const session = useChat((s) => s.sessions[convo.id]);
  const run = session?.run;
  const m = (run?.msgId && convo.messages?.find((x) => x.id === run.msgId)) || convo.messages?.at(-1);
  let Icon = MessageSquare;
  let label = "";
  let color = "text-gray-400";
  let pct = "";
  if (m?.question && run) {
    Icon = MessageCircleQuestion;
    color = "text-amber-300";
    label = t("waiting");
  } else if (run) {
    color = "text-emerald-300 animate-pulse";
    if (m?.toolRunning) {
      const image = !m.toolName || ["generate_image", "edit_image"].includes(m.toolName);
      Icon = image ? Images : ["web_search", "fetch_url"].includes(m.toolName) ? Globe : Wrench;
      if (image && m.progress) pct = Math.round(m.progress.value * 100) + "%";
      label = image ? t("generating") : m.toolName;
    } else if (m?.content && m.status === "streaming" && m.phase !== "thinking") {
      Icon = Loader2;
      color = "text-emerald-300 animate-spin";
      label = t("writing");
    } else {
      Icon = Brain;
      label = t("thinkingDots");
    }
  } else if (m?.error || m?.interrupted) {
    Icon = CircleAlert;
    color = "text-red-400";
    label = m.error || t("replyInterrupted");
  } else if (session?.unread) {
    Icon = CircleCheck;
    color = "text-sky-300";
    label = t("unread");
  }
  const agents = m?.agents?.filter((a) => a.state === "running").length;
  return <>
    <span title={label} aria-label={label || undefined} className="shrink-0"><Icon size={15} className={color} /></span>
    <span className="min-w-0 flex-1">
      <span className="block truncate">{convo.title || t("newChat")}</span>
      {run && label && <span className={`block truncate text-xs ${m?.question ? "text-amber-300" : "text-emerald-300"}`}>
        {label}{pct && " · " + pct}
      </span>}
    </span>
    {!!agents && <span title={t("agents")} className="text-xs text-violet-300">×{agents}</span>}
    {!!session?.queue.length && <span title={t("queued")} className="text-xs text-sky-300">+{session.queue.length}</span>}
  </>;
}
