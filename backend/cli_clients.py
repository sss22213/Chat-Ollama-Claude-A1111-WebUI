"""CLI engines share vision, chat_once and native WebUI MCP sessions."""

import claude_client
import codex_client
import gemini_client

CLI_CLIENTS = {"claude_cli": claude_client, "codex": codex_client, "gemini": gemini_client}
