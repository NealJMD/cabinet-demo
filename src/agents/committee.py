"""Committee agent spawning (parallel query calls).

Stateless committee members (Supervisor, Editor, Red Team) are invoked
via query() and can run in parallel. This module defines the tool sets
and option builders for each role.
"""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import ClaudeAgentOptions

from src import config
from src.mcp_tools.server import slides_mcp_server

# Tool sets by role
ROLE_TOOLS: dict[str, list[str]] = {
    "supervisor": [
        "Read", "Glob", "Grep",
        "mcp__slides__render_slides",
    ],
    "editor": [
        "Read", "Glob", "Grep",
        "mcp__slides__render_slides",
    ],
    "red_team": ["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
}

# Roles that receive the slides MCP server
_SLIDES_ROLES = {"supervisor", "editor"}

# Prompt files by role
ROLE_PROMPTS: dict[str, str] = {
    "supervisor": "supervisor.md",
    "editor": "editor.md",
    "red_team": "red_team.md",
}


def build_reviewer_options(
    role: str,
    effort: str,
    task_dir: str,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions for a stateless reviewer."""
    mcp_servers: dict[str, Any] = {}
    if role in _SLIDES_ROLES:
        mcp_servers["slides"] = slides_mcp_server

    return ClaudeAgentOptions(
        model=config.AGENT_MODEL,
        system_prompt=config.load_system_prompt(ROLE_PROMPTS[role]),
        allowed_tools=ROLE_TOOLS.get(role, ["Read", "Glob", "Grep"]),
        effort=effort,
        cwd=task_dir,
        **({"mcp_servers": mcp_servers} if mcp_servers else {}),
    )
