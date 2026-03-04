"""Deterministic state machine for pipeline orchestration.

The Scheduler is NOT an LLM. It is a Python state machine that accepts
structured directives and orchestrates the agent pipeline by spawning
Agent SDK instances.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Awaitable

from src import config
from src.models import (
    CommitteeGrade,
    Directive,
    FeedbackRound,
    GradeResult,
    Importance,
    OverallAssessment,
    PipelineStage,
    TaskState,
    TokenUsage,
)
from src.scheduler.inbox import has_stop_message, poll_inbox
from src.scheduler.pipeline import (
    StatusCallback,
    run_analyst,
    run_committee_feedback,
    run_committee_grading,
)

logger = logging.getLogger(__name__)


class Scheduler:
    """Deterministic pipeline orchestrator.

    Processes one task at a time. Manages task state, spawns agents via
    the pipeline module, handles inbox messages, and tracks costs.
    """

    def __init__(
        self,
        workspace_dir: Path | None = None,
        status_callback: StatusCallback | None = None,
    ) -> None:
        self.workspace_dir = workspace_dir or config.WORKSPACE_DIR
        self.tasks_dir = self.workspace_dir / "tasks"
        self.inbox_dir = self.workspace_dir / "inbox"
        self._status_callback = status_callback or self._default_status_cb
        self._task_states: dict[str, TaskState] = {}
        self._active_task: str | None = None
        self._pipeline_lock = asyncio.Lock()

        # Ensure directories
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.inbox_dir.mkdir(parents=True, exist_ok=True)

    # ── Public API ────────────────────────────────────────────────────────

    async def create_task(self, directive: Directive) -> str:
        """Create a new task from a directive and start the pipeline."""
        task_id = self._generate_task_id()

        # Determine effort and max rounds from importance
        importance = directive.importance.value
        effort = config.EFFORT_MAP.get(importance, "high")
        max_rounds = config.MAX_ROUNDS.get(importance, 2)

        state = TaskState(
            task_id=task_id,
            stage=PipelineStage.INTAKE,
            importance=directive.importance,
            effort=effort,
            max_rounds=max_rounds,
            directive=directive,
        )

        self._task_states[task_id] = state

        # Create task directory
        task_dir = self.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "deliverables").mkdir(exist_ok=True)
        (task_dir / "working_files").mkdir(exist_ok=True)
        (task_dir / "feedback").mkdir(exist_ok=True)

        # Persist directive
        (task_dir / "directive.json").write_text(
            directive.model_dump_json(indent=2), encoding="utf-8"
        )

        # Persist initial state
        self._persist_state(state)
        self._log_event(task_id, "INTAKE", f"Task created: {task_id}")

        # Start pipeline in background
        asyncio.create_task(self._run_pipeline(task_id))

        return task_id

    def get_task_state(self, task_id: str) -> TaskState | None:
        """Get the current state of a task."""
        return self._task_states.get(task_id)

    # ── Pipeline execution ────────────────────────────────────────────────

    async def _run_pipeline(self, task_id: str) -> None:
        """Execute the full pipeline for a task."""
        async with self._pipeline_lock:
            self._active_task = task_id
            try:
                await self._execute_pipeline(task_id)
            except Exception:
                logger.exception("Pipeline failed for task %s", task_id)
                state = self._task_states[task_id]
                state.error = "Pipeline failed unexpectedly"
                state.stage = PipelineStage.COMPLETE
                self._persist_state(state)
            finally:
                self._active_task = None

    async def _execute_pipeline(self, task_id: str) -> None:
        state = self._task_states[task_id]
        task_dir = self.tasks_dir / task_id

        # ── ANALYSIS ──────────────────────────────────────────────────
        state.stage = PipelineStage.ANALYSIS
        self._persist_state(state)
        self._log_event(task_id, "ANALYSIS", "Starting Analyst")

        if self._check_inbox(state):
            return

        await run_analyst(state, task_dir, self._status_callback, is_revision=False)
        self._persist_state(state)
        self._log_event(task_id, "ANALYSIS", "Analyst completed")

        # ── FEEDBACK / REVISION LOOP ──────────────────────────────────
        committee = config.COMMITTEE_MEMBERS.get(state.importance.value, ["supervisor"])

        while state.revision_round < state.max_rounds:
            if self._check_inbox(state):
                return

            # FEEDBACK
            state.stage = PipelineStage.FEEDBACK
            self._persist_state(state)
            self._log_event(task_id, "FEEDBACK", f"Starting committee (round {state.revision_round + 1})")

            feedback_round = await run_committee_feedback(
                state, task_dir, committee, self._status_callback
            )
            state.feedback_history.append(feedback_round)
            self._persist_state(state)

            # Check if all pass
            if self._all_pass(feedback_round, committee):
                self._log_event(task_id, "FEEDBACK", "All committee members passed")
                break

            state.revision_round += 1

            if state.revision_round >= state.max_rounds:
                self._log_event(
                    task_id, "FEEDBACK",
                    f"Revision cap reached ({state.max_rounds} rounds)"
                )
                break

            # REVISION
            if self._check_inbox(state):
                return

            state.stage = PipelineStage.REVISION
            self._persist_state(state)
            self._log_event(task_id, "REVISION", f"Starting revision (round {state.revision_round})")

            await run_analyst(state, task_dir, self._status_callback, is_revision=True)
            self._persist_state(state)

            # GRADING
            if self._check_inbox(state):
                return

            state.stage = PipelineStage.GRADING
            self._persist_state(state)
            self._log_event(task_id, "GRADING", f"Grading revision (round {state.revision_round})")

            grades = await run_committee_grading(
                state, task_dir, committee, self._status_callback
            )

            # Update passes
            all_pass = True
            for role, grade in grades.items():
                passed = grade.result == GradeResult.PASS
                state.committee_passes[role] = passed
                if not passed:
                    all_pass = False

            self._persist_state(state)

            if all_pass:
                self._log_event(task_id, "GRADING", "All committee members passed after revision")
                break

        # ── DELIVERY ──────────────────────────────────────────────────
        state.stage = PipelineStage.DELIVERY
        self._persist_state(state)
        self._log_event(task_id, "DELIVERY", "Preparing deliverables")

        await self._status_callback(task_id, "COMPLETE", "Deliverable ready.")

        # ── COMPLETE ──────────────────────────────────────────────────
        state.stage = PipelineStage.COMPLETE
        self._persist_state(state)
        self._log_event(
            task_id, "COMPLETE",
            f"Task complete. Tokens: {state.token_usage.input_tokens}in/"
            f"{state.token_usage.output_tokens}out, "
            f"cost: ${state.token_usage.cost_usd:.4f}"
        )

    # ── Helpers ───────────────────────────────────────────────────────────

    def _all_pass(self, feedback: FeedbackRound, members: list[str]) -> bool:
        """Check if all committee members passed in a feedback round."""
        for member in members:
            fb = getattr(feedback, member, None)
            if fb and fb.overall_assessment != OverallAssessment.PASS:
                return False
        return True

    def _check_inbox(self, state: TaskState) -> bool:
        """Poll inbox for STOP messages. Returns True if task should halt."""
        messages = poll_inbox(self.inbox_dir, state.task_id)
        if has_stop_message(messages):
            state.stopped = True
            state.stage = PipelineStage.COMPLETE
            self._persist_state(state)
            self._log_event(state.task_id, "STOP", "Task halted by user request")
            return True
        return False

    def _generate_task_id(self) -> str:
        """Generate a date-based task ID."""
        now = datetime.utcnow()
        date_str = now.strftime("%Y-%m-%d")
        # Count existing tasks for today
        existing = list(self.tasks_dir.glob(f"{date_str}-*"))
        seq = len(existing) + 1
        return f"{date_str}-{seq:03d}"

    def _persist_state(self, state: TaskState) -> None:
        """Write task state to disk for crash recovery."""
        task_dir = self.tasks_dir / state.task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        state_file = task_dir / "state.json"
        state_file.write_text(state.model_dump_json(indent=2), encoding="utf-8")

    def _log_event(self, task_id: str, stage: str, message: str) -> None:
        """Append to the task's pipeline log."""
        task_dir = self.tasks_dir / task_id
        log_file = task_dir / "pipeline.log"
        timestamp = datetime.utcnow().isoformat() + "Z"
        entry = f"[{timestamp}] [{stage}] {message}\n"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(entry)
        logger.info("[%s] [%s] %s", task_id, stage, message)

    @staticmethod
    async def _default_status_cb(task_id: str, stage: str, message: str) -> None:
        logger.info("[%s] [%s] %s", task_id, stage, message)
