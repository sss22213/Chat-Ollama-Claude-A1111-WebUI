"""Codex 與 Gemini 共用的單回合提示與圖片格式。"""

from typing import Any


def guess_media_type(b64: str) -> str:
    if b64.startswith("iVBOR"):
        return "image/png"
    if b64.startswith("/9j/"):
        return "image/jpeg"
    if b64.startswith("UklGR"):
        return "image/webp"
    if b64.startswith("R0lGOD"):
        return "image/gif"
    return "image/png"


def build_prompt(messages: list[dict[str, Any]], system: str) -> tuple[str, list[str]]:
    """把對話攤平成單一提示字串（含 system 與歷史）；回傳 (prompt, 當前訊息的圖片b64)。"""
    turns = [m for m in messages if m.get("role") in ("user", "assistant")]
    last_user = max(
        (i for i, m in enumerate(turns) if m.get("role") == "user"),
        default=len(turns) - 1,
    )
    history = turns[:last_user] if turns else []
    current = turns[last_user] if turns else {"role": "user", "content": ""}

    parts: list[str] = []
    if system:
        parts.append(system.strip())
    if history:
        lines = []
        for m in history:
            c = (m.get("content") or "").strip()
            if c:
                who = "User" if m.get("role") == "user" else "Assistant"
                lines.append(f"{who}: {c}")
        if lines:
            parts.append("Conversation so far:\n" + "\n".join(lines))
    cur = (current.get("content") or "").strip()
    parts.append((("Current user message:\n" if history else "") + cur) or "(no text)")
    return "\n\n".join(parts), (current.get("images") or [])
