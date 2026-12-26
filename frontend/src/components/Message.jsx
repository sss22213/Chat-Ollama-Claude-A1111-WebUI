import { Fragment, memo, useState } from "react";
import Markdown, { defaultUrlTransform } from "react-markdown";

// A1111 的相對圖片網址（./sd_extra_networks/thumb?filename=…）在本 app 指不到東西；
// 模型若照抄這種網址，改走後端代理 /api/a1111-thumb 才顯示得出來。
const A1111_THUMB = /^(?:\.?\/)?sd_extra_networks\/thumb\?/;
export function chatUrlTransform(url, key, node) {
  if (typeof url === "string" && A1111_THUMB.test(url)) {
    return url.replace(A1111_THUMB, "/api/a1111-thumb?");
  }
  return defaultUrlTransform(url, key, node);
}
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import {
  ChevronRight,
  Brain,
  Loader2,
  AlertTriangle,
  User,
  Globe,
  ExternalLink,
  Combine,
  FileText,
  Wrench,
  Zap,
} from "lucide-react";
import ForkConversation from "./ForkConversation";
import ImageBlock from "./ImageBlock";
import ImageNo from "./ImageNo";
import CandidateCards from "./CandidateCards";
import ExampleGallery from "./ExampleGallery";
import { markdownComponents } from "./CodeBlock";
import { useT } from "../i18n";
import { stripEchoedNote } from "../store/chat";

// 長對話時，串流每個 token 都會讓 ChatView 重畫；沒變的訊息不必重新解析 Markdown（很耗時）。
// msg 只有被改到的那則會換成新物件（_patchMessageIn）；imageNo 每次重算是新陣列，比內容就好。
const sameNumbers = (a, b) => a === b || (Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i]));
export default memo(Message, (prev, next) => prev.msg === next.msg && sameNumbers(prev.imageNo, next.imageNo));

function Message({ msg, imageNo }) {
  const t = useT();
  const isUser = msg.role === "user";

  if (msg.role === "reset") {
    return <div className="mb-6 flex items-center gap-3 text-xs text-emerald-400">
      <hr className="flex-1 border-ink-600" />{t("contextReset")}<hr className="flex-1 border-ink-600" />
    </div>;
  }

  if (isUser) {
    return (
      <div className="mb-6 flex justify-end">
        <div className="flex max-w-[85%] items-start gap-3">
          <div className="flex flex-col items-end gap-1.5">
            {(msg.attachments || []).length > 0 && (
              <div className="flex flex-wrap justify-end gap-1.5">
                {msg.attachments.map((a, i) => (
                  <div key={i} className="relative">
                    <img
                      src={a.dataUrl}
                      alt="attachment"
                      className="h-28 w-28 rounded-xl border border-ink-600 object-cover"
                    />
                    <ImageNo n={imageNo?.[i]} />
                  </div>
                ))}
              </div>
            )}
            {msg.content && (
              <div className="whitespace-pre-wrap rounded-2xl rounded-tr-sm bg-ink-700 px-4 py-2.5 text-[0.95rem] leading-relaxed">
                {msg.content}
              </div>
            )}
            <ForkConversation msgId={msg.id} />
          </div>
          <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-ink-600">
            <User size={15} />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="mb-6 flex gap-3">
      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-emerald-600/20 text-emerald-400">
        <span className="text-xs font-bold">AI</span>
      </div>
      <div className="min-w-0 flex-1 space-y-2">
        {msg.compacted && <CompactBadge notices={msg.notices} />}
        {Array.isArray(msg.skills) && <SkillsBadge names={msg.skillNames} slugs={msg.skills} />}

        {msg.thinking ? (
          <Thinking text={msg.thinking} streaming={msg.status === "streaming" && !msg.question && !msg.toolRunning && msg.phase !== "writing"} />
        ) : null}

        {/* 文字與圖交錯：每張圖插在它生成當下那段文字的下面（故事逐場景出圖時就是「場景文字 → 圖」） */}
        {interleave(stripEchoedNote(msg.content), msg.images, msg.inputs).map((part, i) => (
          <Fragment key={i}>
            {part.text.trim() ? (
              <div className="markdown text-[0.95rem]">
                <Markdown
                  remarkPlugins={[remarkGfm]}
                  rehypePlugins={[rehypeHighlight]}
                  urlTransform={chatUrlTransform}
                  components={markdownComponents}
                >
                  {part.text}
                </Markdown>
              </div>
            ) : null}
            {part.images.map((img, j) => (
              <ImageBlock key={j} img={img} no={imageNo?.[(msg.images || []).indexOf(img)]} />
            ))}
            {part.input && (
              <div className="rounded-lg border-l-2 border-sky-500 bg-ink-800 px-3 py-2 text-sm">
                <div className="text-xs text-sky-300">
                  {part.input.question
                    ? (part.text.trim().endsWith(part.input.question) ? t("answerLabel") : part.input.question)
                    : t("steer")}
                </div>
                <div className="whitespace-pre-wrap break-words">{part.input.text}</div>
              </div>
            )}
          </Fragment>
        ))}

        {/* 工具進行中（含生圖進度）放在目前輸出的最後面，也就是下一張圖會出現的位置 */}
        {msg.toolRunning &&
          (msg.toolName === "web_search" || msg.toolName === "fetch_url" ? (
            <WebActivity toolName={msg.toolName} />
          ) : msg.toolName === "read_png_info" ? (
            <PngInfoActivity />
          ) : msg.toolName &&
            !["generate_image", "edit_image"].includes(msg.toolName) ? (
            <ToolActivity toolName={msg.toolName} progress={msg.progress} />
          ) : (
            <GenProgress
              progress={msg.progress}
              editing={msg.toolName === "edit_image"}
            />
          ))}

        {(msg.candidates || []).map((group, i) => (
          <CandidateCards key={i} group={group} />
        ))}

        {(msg.galleries || []).map((g, i) => (
          <ExampleGallery key={i} gallery={g} />
        ))}

        {(msg.sources || []).length > 0 && <Sources sources={msg.sources} />}

        {msg.agents?.map((a) => (
          <details key={a.id} className="rounded-lg bg-ink-800 px-3 py-2 text-sm text-gray-300">
            <summary className="cursor-pointer">{a.id} · {a.model} · {t("agent_" + a.state)}</summary>
            <p className="mt-1 break-words text-gray-400">{a.task}</p>
            <p className="mt-1 whitespace-pre-wrap break-words">{a.result}</p>
          </details>
        ))}
        {msg.cancelled && <p className="text-xs text-gray-400">{t("agent_stopped")}</p>}
        {msg.status !== "streaming" && <ForkConversation msgId={msg.id} />}
        {msg.error && (
          <div className="flex items-start gap-2 rounded-lg border border-red-900/50 bg-red-950/40 px-3 py-2 text-sm text-red-300">
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            <span>{msg.error}</span>
          </div>
        )}

        {msg.interrupted && (
          <div
            data-testid="reply-interrupted"
            className="flex items-start gap-2 rounded-lg border border-amber-900/50 bg-amber-950/30 px-3 py-2 text-sm text-amber-200/90"
          >
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            <span>{t("replyInterrupted")}</span>
          </div>
        )}

        {msg.status === "streaming" &&
          !msg.question &&
          !msg.content &&
          !msg.thinking &&
          !msg.toolRunning && (
            <StreamingDots />
          )}
      </div>
    </div>
  );
}

// 把訊息文字依圖片的 at（生成當下已輸出的文字長度）切段：[{text, images}]。
// 切點落在 ``` 程式碼區塊內時往後挪到區塊結束，免得 markdown 被切壞。
// 舊訊息的圖沒有 at → 全部接在最後（原本的顯示方式）。
export function interleave(content, images, inputs = []) {
  const text = content || "";
  const anchored = [];
  const tail = [];
  for (const img of images || []) {
    (Number.isFinite(img?.at) ? anchored : tail).push(img);
  }
  // 回答與引導也依文字位置插入。同一位置有圖時，以送出當下已生成的張數決定先後。
  const items = anchored.map((img, i) => ({ at: img.at, order: i + 1, img }));
  for (const input of inputs) items.push({ at: input.at, order: (input.imageCount || 0) + 0.5, input });
  const parts = [];
  let pos = 0;
  for (const item of items.sort((a, b) => a.at - b.at || a.order - b.order)) {
    const at = fenceSafe(text, Math.min(Math.max(item.at, 0), text.length));
    const last = parts.at(-1);
    if (last && pos === at && !last.input) {
      if (item.input) last.input = item.input;
      else last.images.push(item.img);
    } else {
      const part = { text: text.slice(pos, at), images: item.img ? [item.img] : [] };
      if (item.input) part.input = item.input;
      parts.push(part);
    }
    pos = at;
  }
  parts.push({ text: text.slice(pos), images: tail });
  return parts;
}

function fenceSafe(text, at) {
  const fences = (text.slice(0, at).match(/```/g) || []).length;
  if (fences % 2 === 0) return at;
  const close = text.indexOf("```", at);
  if (close < 0) return text.length;
  const eol = text.indexOf("\n", close + 3);
  return eol < 0 ? text.length : eol + 1;
}

function StreamingDots() {
  const t = useT();
  return (
    <div className="flex items-center gap-2 text-sm text-gray-500">
      <Loader2 size={14} className="animate-spin" /> {t("thinkingDots")}
    </div>
  );
}

// 觸發時才載入：這則回覆用了哪些技能（App 判斷的，或模型用 load_skill 自己載入的）
function SkillsBadge({ names, slugs }) {
  const t = useT();
  const list = (names?.length ? names : slugs) || [];
  return (
    <div
      data-testid="skills-badge"
      title={t("skillsUsedTitle")}
      className="inline-flex max-w-full items-center gap-1.5 rounded-md bg-ink-700 px-2 py-0.5 text-xs text-gray-300"
    >
      <Zap size={12} className="shrink-0 text-amber-300" />
      <span className="truncate">
        {list.length ? t("skillsUsed", { names: list.join(", ") }) : t("skillsUsedNone")}
      </span>
    </div>
  );
}

function CompactBadge({ notices }) {
  const t = useT();
  return (
    <div className="space-y-1">
      <div className="inline-flex items-center gap-1.5 rounded-md bg-ink-700 px-2 py-0.5 text-xs text-gray-300">
        <Combine size={13} /> {t("summaryBadge")}
      </div>
      {/* 後端提醒：例如思考模式沒給出答案、摘要改用不思考產生 */}
      {(notices || []).map((n, i) => (
        <div
          key={i}
          data-testid="notice"
          className="rounded-md border border-amber-700/60 bg-amber-900/20 px-2 py-1 text-xs leading-relaxed text-amber-200"
        >
          {n.code === "think_fallback"
            ? t(
                n.reason === "truncated"
                  ? "noticeThinkTruncated"
                  : n.reason === "long"
                    ? "noticeThinkLong"
                    : "noticeThinkEmpty"
              )
            : n.code}
        </div>
      ))}
    </div>
  );
}

function PngInfoActivity() {
  const t = useT();
  return (
    <div className="flex items-center gap-2 rounded-lg bg-ink-800 px-3 py-2 text-sm text-gray-300">
      <Loader2 size={15} className="animate-spin" />
      <FileText size={14} />
      {t("pngReading")}
    </div>
  );
}

function WebActivity({ toolName }) {
  const t = useT();
  return (
    <div className="flex items-center gap-2 rounded-lg bg-ink-800 px-3 py-2 text-sm text-sky-300">
      <Loader2 size={15} className="animate-spin" />
      <Globe size={14} />
      {toolName === "fetch_url" ? t("readingPage") : t("searching")}
    </div>
  );
}

// 技能 API 工具（tools.json 宣告的自訂工具）執行中的提示
// 技能工具執行中；MCP 工具有回報進度時（例如 MMD 算圖、sd.cpp 改圖）顯示百分比與目前階段
function ToolActivity({ toolName, progress }) {
  const t = useT();
  const pct = Math.round((progress?.value || 0) * 100);
  return (
    <div className="space-y-1.5 rounded-lg bg-ink-800 px-3 py-2 text-sm text-amber-300">
      <div className="flex min-w-0 items-center gap-2">
        <Loader2 size={15} className="shrink-0 animate-spin" />
        <Wrench size={14} className="shrink-0" />
        {t("callingTool")}
        <code className="truncate text-xs opacity-80">{toolName}</code>
        {progress && (
          <span className="ml-auto shrink-0 tabular-nums text-xs text-gray-400">{pct}%</span>
        )}
      </div>
      {progress && (
        <>
          <div className="h-1 w-full overflow-hidden rounded-full bg-ink-700">
            <div
              className="h-full rounded-full bg-amber-400/80 transition-all duration-300"
              style={{ width: `${Math.max(pct, 3)}%` }}
            />
          </div>
          {progress.text && <div className="truncate text-xs text-gray-400">{progress.text}</div>}
        </>
      )}
    </div>
  );
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function Sources({ sources }) {
  const t = useT();
  return (
    <div className="space-y-1.5 rounded-lg border border-ink-700 bg-ink-850 p-2.5">
      <div className="flex items-center gap-1.5 text-xs font-medium text-gray-400">
        <Globe size={13} /> {t("sourcesLabel")} · {sources.length}
      </div>
      <div className="flex flex-col gap-1">
        {sources.map((s, i) => (
          <a
            key={i}
            href={s.url}
            target="_blank"
            rel="noreferrer"
            title={s.snippet || s.url}
            className="group flex items-start gap-1.5 text-xs text-gray-300 hover:text-sky-300"
          >
            <span className="mt-0.5 w-4 shrink-0 text-right text-gray-500">
              {i + 1}.
            </span>
            <ExternalLink size={12} className="mt-0.5 shrink-0 text-gray-500" />
            <span className="truncate">
              <span className="text-gray-200 group-hover:text-sky-300">
                {s.title || hostOf(s.url)}
              </span>
              <span className="ml-1.5 text-gray-500">{hostOf(s.url)}</span>
            </span>
          </a>
        ))}
      </div>
    </div>
  );
}

function GenProgress({ progress, editing }) {
  const t = useT();
  const pct = Math.round((progress?.value || 0) * 100);
  const label = editing ? t("redrawing") : t("generating");
  return (
    <div className="max-w-md space-y-2 rounded-xl border border-ink-700 bg-ink-850 p-3">
      <div className="flex items-center gap-2 text-sm text-emerald-300">
        <Loader2 size={15} className="animate-spin" />
        {label}…
        <span className="ml-auto tabular-nums text-gray-400">
          {pct}%
          {progress?.steps
            ? ` · ${progress.step ?? 0}/${progress.steps} ${t("stepsUnit")}`
            : ""}
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-ink-700">
        <div
          className="h-full rounded-full bg-emerald-500 transition-all duration-300"
          style={{ width: `${Math.max(pct, 3)}%` }}
        />
      </div>
      {progress?.preview && (
        <img
          src={progress.preview}
          alt="預覽"
          className="mt-1 max-h-72 w-full rounded-lg object-contain opacity-90"
        />
      )}
    </div>
  );
}

function Thinking({ text, streaming }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-ink-700 bg-ink-850">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-3 py-2 text-xs text-gray-400 hover:text-gray-200"
      >
        <ChevronRight
          size={14}
          className={`transition-transform ${open ? "rotate-90" : ""}`}
        />
        <Brain size={14} />
        {t("thinkingTitle")}
        {streaming && <Loader2 size={12} className="animate-spin" />}
      </button>
      {open && (
        <div className="whitespace-pre-wrap border-t border-ink-700 px-3 py-2 text-xs leading-relaxed text-gray-400">
          {text}
        </div>
      )}
    </div>
  );
}
