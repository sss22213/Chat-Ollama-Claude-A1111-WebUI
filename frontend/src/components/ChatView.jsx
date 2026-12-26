import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { contextMessages, imageNumbers, useChat } from "../store/chat";
import { useT } from "../i18n";
import Message from "./Message";
import Composer from "./Composer";
import ChatTools from "./ChatTools";
import { Wand2, Loader2, ChevronUp, ArrowDown } from "lucide-react";

// 一開始只畫最近這麼多則：長對話（上百則、幾十張圖）一次全畫要解析所有 Markdown，畫面會卡住；
// 更早的按上方的按鈕再往前展開（每次再多這麼多則）。
const PAGE = 40;

export default function ChatView() {
  const t = useT();
  const convo = useChat((s) => s.currentConversation());
  const scrollRef = useRef(null);
  // messages 為 undefined 代表正從後端載入中
  const loading = convo && convo.messages === undefined;
  const messages = convo?.messages || [];

  // 上方還沒畫出來的訊息數。換對話（或訊息剛載入）時重算；之後新訊息接在後面照常顯示
  const [win, setWin] = useState({ id: null, hidden: 0 });
  let hidden = 0;
  if (convo && !loading) {
    if (win.id !== convo.id) {
      hidden = Math.max(0, messages.length - PAGE);
      setWin({ id: convo.id, hidden });
    } else {
      hidden = Math.min(win.hidden, Math.max(0, messages.length - PAGE));
    }
  }

  // 串流時自動捲到底
  const contentRef = useRef(null);
  const stick = useRef(true); // 畫面目前在最底嗎
  const [away, setAway] = useState(false);
  const latest = () => {
    stick.current = true;
    setAway(false);
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  useLayoutEffect(latest, [convo?.id, loading]);
  // 在最底時，內容之後才變高（圖片載入完成）也跟著捲到底；使用者往上捲去看舊訊息時不動
  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8;
    setAway(!stick.current);
  };
  useEffect(() => {
    const el = scrollRef.current;
    const inner = contentRef.current;
    if (!el || !inner || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(() => {
      if (stick.current) el.scrollTop = el.scrollHeight;
    });
    ro.observe(inner);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // 往前展開時畫面停在原本看的那則（不然新畫出來的訊息會把內容往下推）
  const heightBefore = useRef(null);
  const showEarlier = () => {
    stick.current = false;
    heightBefore.current = scrollRef.current?.scrollHeight ?? null;
    setWin((w) => ({ ...w, hidden: Math.max(0, Math.min(w.hidden, messages.length) - PAGE) }));
  };
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el && heightBefore.current != null) {
      el.scrollTop += el.scrollHeight - heightBefore.current;
      heightBefore.current = null;
    }
  }, [hidden]);

  return (
    <div className="flex flex-1 flex-col min-h-0">
      <div ref={scrollRef} onScroll={onScroll} className="flex-1 overflow-y-auto">
        <div ref={contentRef} className="mx-auto w-full max-w-3xl px-4 py-6">
          {loading ? (
            <LoadingState />
          ) : messages.length === 0 ? (
            <EmptyState />
          ) : (
            (() => {
              // 圖上的編號（#1 最舊），可以跟 AI 說「把 #3 加到範例圖」；用全部訊息算，沒畫出來的也佔編號
              const numbers = imageNumbers(contextMessages(messages));
              return (
                <>
                  {hidden > 0 && (
                    <div className="mb-4 flex justify-center">
                      <button
                        type="button"
                        onClick={showEarlier}
                        data-testid="show-earlier"
                        className="flex items-center gap-1.5 rounded-full border border-ink-600 px-4 py-1.5 text-xs text-gray-300 hover:bg-ink-750"
                      >
                        <ChevronUp size={14} />
                        {t("showEarlier", { n: hidden })}
                      </button>
                    </div>
                  )}
                  {messages.slice(hidden).map((m) => (
                    <Message key={m.id} msg={m} imageNo={numbers.get(m.id)} />
                  ))}
                </>
              );
            })()
          )}
        </div>
      </div>
      <div className="relative">
        {away && (
          <button onClick={latest} title={t("jumpLatest")} aria-label={t("jumpLatest")}
            className="absolute bottom-3 left-1/2 z-10 -translate-x-1/2 rounded-full border border-ink-600 bg-ink-800 p-2 shadow-lg hover:bg-ink-700">
            <ArrowDown size={17} />
          </button>
        )}
      </div>
      <ChatTools key={`tools-${convo?.id}`} />
      <Composer key={convo?.id} />
    </div>
  );
}

function LoadingState() {
  const t = useT();
  return (
    <div className="flex items-center justify-center gap-2 py-24 text-sm text-gray-500">
      <Loader2 size={16} className="animate-spin" /> {t("loading")}
    </div>
  );
}

function EmptyState() {
  const t = useT();
  const gemini = useChat((s) => s.settings.engine === "gemini");
  return (
    <div className="flex flex-col items-center justify-center gap-3 py-24 text-center text-gray-400">
      <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-ink-800">
        <Wand2 size={26} className="text-emerald-400" />
      </div>
      <h1 className="text-xl font-semibold text-gray-200">{t("emptyTitle")}</h1>
      <p className="max-w-md text-sm leading-relaxed">
        {t(gemini ? "geminiDesc" : "emptyDesc")}
        <br />
        {t("emptyHint")}
      </p>
    </div>
  );
}
