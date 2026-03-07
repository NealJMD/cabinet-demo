"""Committee agent spawning (parallel query calls).

Stateless committee members (Supervisor, Editor, Red Team, Fact Checker)
are invoked via query() and can run in parallel. This module defines the
tool sets and option builders for each role.

All reviewers use a plain-string system prompt (via config.load_prompt)
rather than the SystemPromptPreset, skipping the large Claude Code
system prompt to reduce token cost.
"""

from __future__ import annotations

from claude_agent_sdk import ClaudeAgentOptions

from src import config

# Tool sets by role
ROLE_TOOLS: dict[str, list[str]] = {
    "supervisor": ["Read", "Glob", "Grep"],
    "editor": ["Read", "Glob", "Grep"],
    "red_team": ["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
    "fact_checker": ["Read", "Glob", "Grep", "WebSearch", "WebFetch", "Bash"],
}

# Prompt files by role
ROLE_PROMPTS: dict[str, str] = {
    "supervisor": "supervisor.md",
    "editor": "editor.md",
    "red_team": "red_team.md",
    "fact_checker": "fact_checker.md",
}


def build_reviewer_options(
    role: str,
    effort: str,
    task_dir: str,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions for a stateless reviewer.

    Uses a plain-string system prompt (not SystemPromptPreset) to avoid
    prepending the large Claude Code system prompt.
    """
    return ClaudeAgentOptions(
        model=config.AGENT_MODEL,
        system_prompt=config.load_prompt(ROLE_PROMPTS[role]),
        allowed_tools=ROLE_TOOLS.get(role, ["Read", "Glob", "Grep"]),
        effort=effort,
        cwd=task_dir,
    )
