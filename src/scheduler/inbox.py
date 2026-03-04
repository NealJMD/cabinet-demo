"""Inbox polling and message handling for the Scheduler.

The Scheduler checks the inbox/ directory at every stage transition for
STOP or UPDATE messages from the Consultant.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from src.models import InboxMessage, InboxMessageType

logger = logging.getLogger(__name__)


def poll_inbox(inbox_dir: Path, task_id: str) -> list[InboxMessage]:
    """Check for inbox messages targeting a specific task.

    Reads and removes matching JSON files from the inbox directory.
    Returns messages sorted by filename (timestamp order).
    """
    if not inbox_dir.exists():
        return []

    messages: list[InboxMessage] = []
    for filepath in sorted(inbox_dir.glob("*.json")):
        try:
            data = json.loads(filepath.read_text(encoding="utf-8"))
            msg = InboxMessage.model_validate(data)
            if msg.task_id == task_id:
                messages.append(msg)
                filepath.unlink()  # consume the message
                logger.info("Consumed inbox message: %s (%s)", filepath.name, msg.type)
        except Exception:
            logger.exception("Failed to parse inbox message: %s", filepath)

    return messages


def has_stop_message(messages: list[InboxMessage]) -> bool:
    """Check if any message is a STOP."""
    return any(m.type == InboxMessageType.STOP for m in messages)


def get_update_directive(messages: list[InboxMessage]) -> InboxMessage | None:
    """Return the latest UPDATE message, if any."""
    updates = [m for m in messages if m.type == InboxMessageType.UPDATE]
    return updates[-1] if updates else None
