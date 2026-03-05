"""Fact Checker agent session management.

The Fact Checker runs as a ClaudeSDKClient session with web search
access. It signals completion via the finish_fact_check MCP tool.
"""

from __future__ import annotations

from claude_agent_sdk import ClaudeAgentOptions

from src import config
from src.mcp_tools.server import fact_checker_mcp_server

# Tool set for the Fact Checker
FACT_CHECKER_TOOLS = [
    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "Bash",
    "mcp__cabinet__finish_fact_check",
]


def build_fact_checker_options(
    effort: str,
    task_dir: str,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions for a Fact Checker session."""
    return ClaudeAgentOptions(
        model=config.AGENT_MODEL,
        system_prompt=config.load_system_prompt("fact_checker.md"),
        allowed_tools=FACT_CHECKER_TOOLS,
        permission_mode="acceptEdits",
        effort=effort,
        cwd=task_dir,
        mcp_servers={"cabinet": fact_checker_mcp_server},
    )
