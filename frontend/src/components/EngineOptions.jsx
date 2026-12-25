import { useChat } from "../store/chat";
import { useT } from "../i18n";

const ENGINES = [
  ["ollama", "Ollama"],
  ["claude_cli", "Claude CLI"],
  ["codex", "Codex CLI"],
  ["gemini", "Gemini (agy)"],
  ["strata", "Strata"],
];

// Gemini 模型與推理強度分開選。選單用短名稱，完整 ID 保留在 value / title。
export function modelLabel(model, detailed = false) {
  const { name, label, engine } = model;
  if (engine === "gemini" && label) return label.replace(/^Gemini /, "");
  if (detailed && label && label.toLowerCase() !== name.toLowerCase()) return `${name} · ${label}`;
  return name;
}

export default function EngineOptions() {
  const engines = useChat((s) => s.engines);
  const t = useT();
  return ENGINES.map(([id, label]) => (
    <option key={id} value={id} disabled={!engines[id]}>
      {engines[id] ? label : `${label} · ${t("engineUnavailable")}`}
    </option>
  ));
}
