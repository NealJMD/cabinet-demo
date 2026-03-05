"""Analyst agent spawning and management.

The Analyst is spawned by the Scheduler (via pipeline.py) as a
ClaudeSDKClient session with full sandbox access. This module provides
helper utilities for Analyst configuration.
"""

from __future__ import annotations

from claude_agent_sdk import ClaudeAgentOptions

from src import config
from src.mcp_tools.server import analyst_mcp_server, slides_mcp_server

# Tool set for the Analyst
ANALYST_TOOLS = [
    "Read", "Write", "Edit", "Bash", "Glob", "Grep",
    "WebSearch", "WebFetch",
    "mcp__cabinet__finish_task",
    "mcp__slides__render_slides",
]


def build_analyst_options(
    effort: str,
    task_dir: str,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions for an Analyst session."""
    return ClaudeAgentOptions(
        model=config.AGENT_MODEL,
        system_prompt=config.load_system_prompt("analyst.md"),
        allowed_tools=ANALYST_TOOLS,
        permission_mode="acceptEdits",
        effort=effort,
        cwd=task_dir,
        mcp_servers={
            "cabinet": analyst_mcp_server,
            "slides": slides_mcp_server,
        },
    )
