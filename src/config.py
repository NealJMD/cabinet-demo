"""Environment variables and settings for Cloud Cabinet Local Demo."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── Required ──────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")

# ── Model ─────────────────────────────────────────────────────────────────────
AGENT_MODEL: str = os.environ.get("AGENT_MODEL", "sonnet")

# ── Server ────────────────────────────────────────────────────────────────────
PORT: int = int(os.environ.get("PORT", "8000"))

# ── Paths ─────────────────────────────────────────────────────────────────────
WORKSPACE_DIR: Path = Path(
    os.environ.get("WORKSPACE_DIR", "~/workspace/cabinet-workspace")
).expanduser().resolve()
TASKS_DIR: Path = WORKSPACE_DIR / "tasks"
INBOX_DIR: Path = WORKSPACE_DIR / "inbox"
PROMPTS_DIR: Path = Path(__file__).resolve().parent.parent / "prompts"

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO")

# ── Effort mapping (importance → SDK effort parameter) ────────────────────────
EFFORT_MAP: dict[str, str] = {
    "low": "medium",
    "normal": "high",
    "high": "high",
    "very_high": "high",
}

# ── Revision limits by importance ─────────────────────────────────────────────
MAX_ROUNDS: dict[str, int] = {
    "low": 1,
    "normal": 2,
    "high": 3,
    "very_high": 5,
}

# ── Committee composition by importance ───────────────────────────────────────
COMMITTEE_MEMBERS: dict[str, list[str]] = {
    "low": ["supervisor"],
    "normal": ["supervisor", "editor"],
    "high": ["supervisor", "editor", "fact_checker", "red_team"],
    "very_high": ["supervisor", "editor", "fact_checker", "red_team"],
}

# ── Selective re-review ──────────────────────────────────────────────────────
# Roles that always re-run on revision rounds even if they passed.
# The editor always re-runs because revisions can introduce new style issues.
ALWAYS_RERUN_ROLES: set[str] = {"editor"}

# ── Directive compression ────────────────────────────────────────────────────
# Roles that receive the full directive JSON (including user_message_history).
# All others get a compressed version with only request_summary, deliverables,
# and constraints.
FULL_DIRECTIVE_ROLES: set[str] = {"supervisor"}


def ensure_dirs() -> None:
    """Create workspace directories if they don't exist."""
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)


def load_prompt(filename: str) -> str:
    """Load a prompt file from the prompts/ directory as raw text."""
    path = PROMPTS_DIR / filename
    return path.read_text(encoding="utf-8")


def load_system_prompt(filename: str) -> dict:
    """Load a prompt and return a SystemPromptPreset that appends to the
    base Claude Code system prompt rather than replacing it.

    Returns a dict matching the SystemPromptPreset TypedDict:
        {"type": "preset", "preset": "claude_code", "append": "<prompt text>"}
    """
    text = load_prompt(filename)
    return {"type": "preset", "preset": "claude_code", "append": text}
