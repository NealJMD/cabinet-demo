"""Consultant agent session management.

The Consultant is a persistent ClaudeSDKClient session that serves as
the sole interface between the user and the system. It maintains full
conversation history and has custom MCP tools for Scheduler communication.
"""

from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Callable, Awaitable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
)

from src import config
from src.mcp_tools.server import consultant_mcp_server

logger = logging.getLogger(__name__)


class ConsultantSession:
    """Manages the persistent Consultant agent session."""

    def __init__(self) -> None:
        self._client: ClaudeSDKClient | None = None
        self._connected = False

    async def start(self) -> None:
        """Initialize the Consultant's ClaudeSDKClient session."""
        options = ClaudeAgentOptions(
            model=config.AGENT_MODEL,
            system_prompt=config.load_system_prompt("consultant.md"),
            allowed_tools=[
                "Read", "Write", "Edit", "Bash", "Glob", "Grep",
                "WebSearch", "WebFetch",
                "mcp__cabinet__submit_directive",
                "mcp__cabinet__send_inbox_message",
                "mcp__cabinet__check_task_status",
            ],
            permission_mode="acceptEdits",
            cwd=str(config.WORKSPACE_DIR),
            mcp_servers={"cabinet": consultant_mcp_server},
        )
        self._client = ClaudeSDKClient(options=options)
        await self._client.connect()
        self._connected = True
        logger.info("Consultant session started")

    async def send_message(self, user_message: str) -> AsyncIterator[str]:
        """Send a user message to the Consultant and yield response text chunks.

        Yields text blocks as they arrive from the Consultant's response.
        """
        if not self._client or not self._connected:
            await self.start()

        assert self._client is not None

        await self._client.query(user_message)
        async for msg in self._client.receive_response():
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        yield block.text
            elif isinstance(msg, ResultMessage):
                if msg.is_error and msg.result:
                    yield f"\n\n[Error: {msg.result}]"
                logger.info(
                    "Consultant turn: %d turns, cost=$%.4f",
                    msg.num_turns,
                    msg.total_cost_usd or 0,
                )

    async def stop(self) -> None:
        """Disconnect the Consultant session."""
        if self._client and self._connected:
            await self._client.disconnect()
            self._connected = False
            logger.info("Consultant session stopped")
