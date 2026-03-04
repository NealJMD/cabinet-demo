"""MCP server configurations for different agent roles.

Creates in-process MCP servers using create_sdk_mcp_server, each bundling
only the tools that the target agent role needs.
"""

from __future__ import annotations

from claude_agent_sdk import create_sdk_mcp_server

from .cabinet_tools import (
    check_task_status,
    finish_fact_check,
    finish_task,
    send_inbox_message,
    submit_directive,
)

# Consultant server: submit_directive, send_inbox_message, check_task_status
consultant_mcp_server = create_sdk_mcp_server(
    name="cabinet",
    version="1.0.0",
    tools=[submit_directive, send_inbox_message, check_task_status],
)

# Analyst server: finish_task only
analyst_mcp_server = create_sdk_mcp_server(
    name="cabinet",
    version="1.0.0",
    tools=[finish_task],
)

# Fact Checker server: finish_fact_check only
fact_checker_mcp_server = create_sdk_mcp_server(
    name="cabinet",
    version="1.0.0",
    tools=[finish_fact_check],
)
