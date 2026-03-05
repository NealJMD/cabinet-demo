"""Unit tests for custom MCP tools.

Tests the five MCP tool functions directly via their .handler attribute,
since @tool decorated functions become SdkMcpTool objects.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.mcp_tools.cabinet_tools import (
    check_task_status,
    clear_result_future,
    create_result_future,
    finish_fact_check,
    finish_task,
    render_slides,
    send_inbox_message,
    set_scheduler,
    submit_directive,
)
from src.models import (
    AnalystCompletion,
    Importance,
    OverallAssessment,
    PipelineStage,
    TaskState,
)


@pytest.fixture
def mock_scheduler(tmp_path: Path) -> MagicMock:
    scheduler = MagicMock()
    scheduler.workspace_dir = tmp_path
    scheduler.create_task = AsyncMock(return_value="2026-03-04-001")
    scheduler.get_task_state = MagicMock(
        return_value=TaskState(
            task_id="2026-03-04-001",
            stage=PipelineStage.ANALYSIS,
            importance=Importance.NORMAL,
        )
    )
    scheduler._task_states = {}
    return scheduler


@pytest.fixture(autouse=True)
def bind_scheduler(mock_scheduler: MagicMock) -> None:
    set_scheduler(mock_scheduler)


class TestSubmitDirective:
    async def test_creates_task(self, mock_scheduler: MagicMock) -> None:
        result = await submit_directive.handler({
            "directive": {
                "type": "standard",
                "importance": "normal",
                "request_summary": "Test task",
                "deliverables": [
                    {"description": "test doc", "format": "md", "filename": "test.md"}
                ],
            }
        })
        assert "Task created" in result["content"][0]["text"]
        mock_scheduler.create_task.assert_called_once()

    async def test_returns_task_id(self, mock_scheduler: MagicMock) -> None:
        result = await submit_directive.handler({
            "directive": {
                "type": "standard",
                "importance": "high",
                "request_summary": "Important task",
                "deliverables": [
                    {"description": "report", "format": "md", "filename": "report.md"}
                ],
            }
        })
        assert "2026-03-04-001" in result["content"][0]["text"]


class TestCheckTaskStatus:
    async def test_returns_status(self, mock_scheduler: MagicMock) -> None:
        result = await check_task_status.handler({"task_id": "2026-03-04-001"})
        text = result["content"][0]["text"]
        data = json.loads(text)
        assert data["task_id"] == "2026-03-04-001"
        assert data["stage"] == "ANALYSIS"

    async def test_nonexistent_task(self, mock_scheduler: MagicMock) -> None:
        mock_scheduler.get_task_state.return_value = None
        result = await check_task_status.handler({"task_id": "nonexistent"})
        assert "No task found" in result["content"][0]["text"]


class TestFinishTask:
    async def test_resolves_future(self) -> None:
        future = create_result_future("finish_task")
        result = await finish_task.handler({
            "deliverable_paths": ["deliverables/memo.md"],
            "working_file_paths": ["working_files/gen.py"],
            "summary_path": "summary.md",
            "checkpoint_path": "checkpoint.json",
        })
        assert "acknowledged" in result["content"][0]["text"]
        assert future.done()
        completion = future.result()
        assert isinstance(completion, AnalystCompletion)
        assert completion.deliverable_paths == ["deliverables/memo.md"]
        clear_result_future("finish_task")


class TestFinishFactCheck:
    async def test_resolves_future(self) -> None:
        future = create_result_future("finish_fact_check")
        result = await finish_fact_check.handler({
            "feedback": {
                "agent": "fact_checker",
                "overall_assessment": "pass",
                "items": [],
                "fact_check_results": [
                    {
                        "claim": "Test claim",
                        "status": "verified",
                        "source": "https://example.com",
                        "confidence": "high",
                    }
                ],
            }
        })
        assert "acknowledged" in result["content"][0]["text"]
        assert future.done()
        clear_result_future("finish_fact_check")


class TestJsonStringDeserialization:
    """Verify that tools handle JSON-string args from the @tool schema bug."""

    async def test_submit_directive_accepts_json_string(self, mock_scheduler: MagicMock) -> None:
        """The @tool decorator maps dict → 'type: string', so the SDK may
        send the directive as a JSON-encoded string instead of a dict."""
        directive_dict = {
            "type": "standard",
            "importance": "normal",
            "request_summary": "Test via string",
            "deliverables": [
                {"description": "doc", "format": "md", "filename": "test.md"}
            ],
        }
        result = await submit_directive.handler({
            "directive": json.dumps(directive_dict)
        })
        assert "Task created" in result["content"][0]["text"]

    async def test_send_inbox_message_accepts_json_string(self, mock_scheduler: MagicMock, tmp_path: Path) -> None:
        inbox_dir = tmp_path / "inbox"
        inbox_dir.mkdir(exist_ok=True)
        msg_dict = {"type": "STOP", "task_id": "2026-03-04-001", "reason": "test"}
        result = await send_inbox_message.handler({
            "message": json.dumps(msg_dict)
        })
        assert "delivered" in result["content"][0]["text"]

    async def test_finish_task_accepts_json_string_lists(self) -> None:
        future = create_result_future("finish_task")
        result = await finish_task.handler({
            "deliverable_paths": json.dumps(["deliverables/memo.md"]),
            "working_file_paths": json.dumps(["working_files/gen.py"]),
            "summary_path": "summary.md",
            "checkpoint_path": "checkpoint.json",
        })
        assert "acknowledged" in result["content"][0]["text"]
        assert future.done()
        completion = future.result()
        assert completion.deliverable_paths == ["deliverables/memo.md"]
        clear_result_future("finish_task")

    async def test_finish_fact_check_accepts_json_string(self) -> None:
        future = create_result_future("finish_fact_check")
        feedback_dict = {
            "agent": "fact_checker",
            "overall_assessment": "pass",
            "items": [],
        }
        result = await finish_fact_check.handler({
            "feedback": json.dumps(feedback_dict)
        })
        assert "acknowledged" in result["content"][0]["text"]
        assert future.done()
        clear_result_future("finish_fact_check")


class TestSendInboxMessage:
    async def test_writes_message_file(self, mock_scheduler: MagicMock, tmp_path: Path) -> None:
        inbox_dir = tmp_path / "inbox"
        inbox_dir.mkdir(exist_ok=True)

        result = await send_inbox_message.handler({
            "message": {
                "type": "STOP",
                "task_id": "2026-03-04-001",
                "reason": "User cancelled",
            }
        })
        assert "delivered" in result["content"][0]["text"]

        # Check that a file was written to inbox
        files = list(inbox_dir.glob("*.json"))
        assert len(files) == 1
        data = json.loads(files[0].read_text())
        assert data["type"] == "STOP"


class TestRenderSlides:
    async def test_rejects_relative_path(self) -> None:
        result = await render_slides.handler({"pptx_path": "deliverables/deck.pptx"})
        text = result["content"][0]["text"]
        assert "absolute path" in text.lower()

    async def test_rejects_nonexistent_file(self, tmp_path: Path) -> None:
        path = tmp_path / "nonexistent.pptx"
        result = await render_slides.handler({"pptx_path": str(path)})
        text = result["content"][0]["text"]
        assert "not found" in text.lower()

    async def test_rejects_non_pptx(self, tmp_path: Path) -> None:
        txt_file = tmp_path / "report.txt"
        txt_file.write_text("hello")
        result = await render_slides.handler({"pptx_path": str(txt_file)})
        text = result["content"][0]["text"]
        assert "not a .pptx" in text.lower()
