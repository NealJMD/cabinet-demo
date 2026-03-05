"""Unit tests for the Scheduler state machine.

Tests state transitions, revision limit enforcement, inbox message handling,
effort derivation, and crash recovery from persisted state.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.models import (
    CommitteeFeedback,
    Directive,
    DirectiveType,
    FeedbackRound,
    GradeResult,
    Importance,
    OverallAssessment,
    PipelineStage,
    TaskState,
)
from src.scheduler.scheduler import Scheduler


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    return tmp_path


@pytest.fixture
def scheduler(tmp_workspace: Path) -> Scheduler:
    return Scheduler(workspace_dir=tmp_workspace, status_callback=AsyncMock())


@pytest.fixture
def sample_directive() -> Directive:
    return Directive(
        type=DirectiveType.STANDARD,
        importance=Importance.NORMAL,
        request_summary="Write a market analysis memo",
        deliverables=[
            {"description": "Market analysis memo", "format": "md", "filename": "memo.md"}
        ],
        constraints=["Max 5 pages"],
    )


class TestTaskCreation:
    """Tests for task ID generation and directory setup."""

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_create_task_returns_task_id(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)
        assert task_id is not None
        assert len(task_id) > 0

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_create_task_creates_directories(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)
        task_dir = scheduler.tasks_dir / task_id
        assert task_dir.exists()
        assert (task_dir / "deliverables").exists()
        assert (task_dir / "working_files").exists()
        assert (task_dir / "feedback").exists()

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_create_task_persists_directive(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)
        directive_file = scheduler.tasks_dir / task_id / "directive.json"
        assert directive_file.exists()
        data = json.loads(directive_file.read_text())
        assert data["request_summary"] == "Write a market analysis memo"

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_create_task_persists_state(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)
        state_file = scheduler.tasks_dir / task_id / "state.json"
        assert state_file.exists()
        data = json.loads(state_file.read_text())
        assert data["stage"] == "INTAKE"


class TestEffortDerivation:
    """Tests that effort is correctly derived from importance."""

    @patch("src.scheduler.scheduler.asyncio.create_task")
    @pytest.mark.parametrize(
        "importance,expected_effort",
        [
            (Importance.LOW, "medium"),
            (Importance.NORMAL, "high"),
            (Importance.HIGH, "high"),
            (Importance.VERY_HIGH, "max"),
        ],
    )
    async def test_effort_mapping(
        self,
        mock_create_task: MagicMock,
        scheduler: Scheduler,
        importance: Importance,
        expected_effort: str,
    ) -> None:
        directive = Directive(
            type=DirectiveType.STANDARD,
            importance=importance,
            request_summary="Test",
            deliverables=[{"description": "test", "format": "md", "filename": "t.md"}],
        )
        task_id = await scheduler.create_task(directive)
        state = scheduler.get_task_state(task_id)
        assert state is not None
        assert state.effort == expected_effort


class TestRevisionLimits:
    """Tests that revision limits are correctly set by importance."""

    @patch("src.scheduler.scheduler.asyncio.create_task")
    @pytest.mark.parametrize(
        "importance,expected_max",
        [
            (Importance.LOW, 1),
            (Importance.NORMAL, 2),
            (Importance.HIGH, 3),
            (Importance.VERY_HIGH, 5),
        ],
    )
    async def test_max_rounds(
        self,
        mock_create_task: MagicMock,
        scheduler: Scheduler,
        importance: Importance,
        expected_max: int,
    ) -> None:
        directive = Directive(
            type=DirectiveType.STANDARD,
            importance=importance,
            request_summary="Test",
            deliverables=[{"description": "test", "format": "md", "filename": "t.md"}],
        )
        task_id = await scheduler.create_task(directive)
        state = scheduler.get_task_state(task_id)
        assert state is not None
        assert state.max_rounds == expected_max


class TestStateMachineHelpers:
    """Tests for helper methods on the Scheduler."""

    def test_all_pass_single_member(self, scheduler: Scheduler) -> None:
        feedback = FeedbackRound(
            round=1,
            supervisor=CommitteeFeedback(
                agent="supervisor",
                overall_assessment=OverallAssessment.PASS,
            ),
        )
        assert scheduler._all_pass(feedback, ["supervisor"]) is True

    def test_all_pass_fails_on_needs_revision(self, scheduler: Scheduler) -> None:
        feedback = FeedbackRound(
            round=1,
            supervisor=CommitteeFeedback(
                agent="supervisor",
                overall_assessment=OverallAssessment.NEEDS_REVISION,
            ),
        )
        assert scheduler._all_pass(feedback, ["supervisor"]) is False

    def test_all_pass_multiple_members(self, scheduler: Scheduler) -> None:
        feedback = FeedbackRound(
            round=1,
            supervisor=CommitteeFeedback(
                agent="supervisor",
                overall_assessment=OverallAssessment.PASS,
            ),
            editor=CommitteeFeedback(
                agent="editor",
                overall_assessment=OverallAssessment.PASS,
            ),
        )
        assert scheduler._all_pass(feedback, ["supervisor", "editor"]) is True


class TestGetTaskState:
    """Tests for retrieving task state."""

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_get_existing_task(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)
        state = scheduler.get_task_state(task_id)
        assert state is not None
        assert state.task_id == task_id

    def test_get_nonexistent_task(self, scheduler: Scheduler) -> None:
        state = scheduler.get_task_state("nonexistent")
        assert state is None


class TestInboxHandling:
    """Tests for inbox message processing."""

    @patch("src.scheduler.scheduler.asyncio.create_task")
    async def test_stop_message_halts_task(
        self, mock_create_task: MagicMock, scheduler: Scheduler, sample_directive: Directive
    ) -> None:
        task_id = await scheduler.create_task(sample_directive)

        # Write a STOP message to inbox
        inbox_msg = {
            "type": "STOP",
            "task_id": task_id,
            "reason": "User cancelled",
        }
        msg_file = scheduler.inbox_dir / "test_stop.json"
        msg_file.write_text(json.dumps(inbox_msg))

        state = scheduler.get_task_state(task_id)
        assert state is not None
        result = scheduler._check_inbox(state)
        assert result is True
        assert state.stopped is True
