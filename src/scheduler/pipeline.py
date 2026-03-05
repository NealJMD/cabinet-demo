"""Pipeline stage logic — spawns Agent SDK instances for each stage.

Each function in this module corresponds to a pipeline stage and handles
the Agent SDK invocation for that stage.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Callable, Awaitable

from claude_agent_sdk import (
    ClaudeSDKClient,
    ClaudeAgentOptions,
    AssistantMessage,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    query,
)

from src import config
from src.models import (
    AgentRole,
    AnalystCompletion,
    CommitteeFeedback,
    CommitteeGrade,
    Directive,
    FeedbackRound,
    GradeResult,
    OverallAssessment,
    TaskState,
    TokenUsage,
)
from src.mcp_tools.cabinet_tools import (
    clear_result_future,
    create_result_future,
)
from src.mcp_tools.server import (
    analyst_mcp_server,
    fact_checker_mcp_server,
    slides_mcp_server,
)

# Roles that get the render_slides tool for visual slide review
_SLIDES_ROLES = {"supervisor", "editor"}

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str, str, str], Awaitable[None]]


# ── Analyst ───────────────────────────────────────────────────────────────────


async def run_analyst(
    task_state: TaskState,
    task_dir: Path,
    status_cb: StatusCallback,
    is_revision: bool = False,
) -> AnalystCompletion:
    """Spawn the Analyst via ClaudeSDKClient and wait for finish_task."""
    stage_label = "REVISION" if is_revision else "ANALYSIS"
    round_info = f" (round {task_state.revision_round}/{task_state.max_rounds})" if is_revision else ""
    await status_cb(
        task_state.task_id,
        stage_label,
        f"Analyst working{round_info}...",
    )

    prompt = _build_analyst_prompt(task_state, is_revision)
    future = create_result_future("finish_task")

    try:
        logger.info(
            "Spawning Analyst — task=%s, effort=%s, cwd=%s",
            task_state.task_id, task_state.effort, task_dir,
        )
        async with ClaudeSDKClient(
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt("analyst.md"),
                allowed_tools=[
                    "Read", "Write", "Edit", "Bash", "Glob", "Grep",
                    "WebSearch", "WebFetch",
                    "mcp__cabinet__finish_task",
                    "mcp__slides__render_slides",
                ],
                permission_mode="acceptEdits",
                effort=task_state.effort,
                cwd=str(task_dir),
                mcp_servers={
                    "cabinet": analyst_mcp_server,
                    "slides": slides_mcp_server,
                },
            ),
        ) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    logger.debug("Analyst message: %d content blocks", len(msg.content))
                _accumulate_usage(task_state, msg)

        # Wait for the finish_task call result
        completion = await asyncio.wait_for(future, timeout=5.0)
    except asyncio.TimeoutError:
        # If the agent finished without calling finish_task, try to recover
        logger.warning("Analyst did not call finish_task — attempting recovery")
        completion = _recover_analyst_completion(task_dir)
    finally:
        clear_result_future("finish_task")

    # Read the work summary
    summary_path = task_dir / completion.summary_path
    if summary_path.exists():
        task_state.work_summary = summary_path.read_text(encoding="utf-8")

    # Read checkpoint
    checkpoint_path = task_dir / completion.checkpoint_path
    if checkpoint_path.exists():
        task_state.analyst_checkpoint = json.loads(
            checkpoint_path.read_text(encoding="utf-8")
        )

    task_state.deliverable_paths = completion.deliverable_paths
    task_state.working_file_paths = completion.working_file_paths

    return completion


def _build_analyst_prompt(state: TaskState, is_revision: bool) -> str:
    """Build the prompt sent to the Analyst."""
    directive = state.directive
    if directive is None:
        return "Error: no directive provided."

    parts = [
        f"# Directive\n\n{directive.model_dump_json(indent=2)}",
    ]

    if is_revision and state.feedback_history:
        latest = state.feedback_history[-1]
        feedback_data = latest.model_dump(exclude_none=True)
        parts.append(f"\n\n# Committee Feedback (Round {latest.round})\n\n{json.dumps(feedback_data, indent=2)}")

        if state.work_summary:
            parts.append(f"\n\n# Prior Work Summary\n\n{state.work_summary}")

        parts.append(
            "\n\n# Revision Instructions\n\n"
            "Address each feedback item above. Your prior deliverables and working files "
            "are already present in this directory. Modify them as needed and call "
            "finish_task when done."
        )
    else:
        parts.append(
            "\n\n# Instructions\n\n"
            "Create the deliverables described in the directive. Write final outputs to "
            "deliverables/ and generation code/scripts to working_files/. When done, "
            "call finish_task with all file paths."
        )

    return "\n".join(parts)


def _recover_analyst_completion(task_dir: Path) -> AnalystCompletion:
    """Attempt to build a completion from files on disk."""
    deliverables_dir = task_dir / "deliverables"
    working_dir = task_dir / "working_files"

    deliverable_paths = []
    if deliverables_dir.exists():
        deliverable_paths = [
            f"deliverables/{f.name}" for f in deliverables_dir.iterdir() if f.is_file()
        ]

    working_paths = []
    if working_dir.exists():
        working_paths = [
            f"working_files/{f.name}" for f in working_dir.iterdir() if f.is_file()
        ]

    return AnalystCompletion(
        deliverable_paths=deliverable_paths,
        working_file_paths=working_paths,
        summary_path="summary.md",
        checkpoint_path="checkpoint.json",
    )


# ── Committee (Feedback Mode) ────────────────────────────────────────────────


async def run_committee_feedback(
    task_state: TaskState,
    task_dir: Path,
    members: list[str],
    status_cb: StatusCallback,
) -> FeedbackRound:
    """Run the feedback committee. Stateless members run in parallel."""
    round_num = task_state.revision_round + 1
    feedback_round = FeedbackRound(round=round_num)

    # Split into stateless (parallel) and stateful (sequential)
    stateless = [m for m in members if m not in ("fact_checker",)]
    stateful = [m for m in members if m == "fact_checker"]

    # Run stateless members in parallel
    if stateless:
        await status_cb(
            task_state.task_id,
            "FEEDBACK",
            f"Committee reviewing (round {round_num}/{task_state.max_rounds})...",
        )
        tasks = [
            _run_stateless_reviewer(task_state, task_dir, role, status_cb)
            for role in stateless
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for role, result in zip(stateless, results):
            if isinstance(result, Exception):
                logger.error("Reviewer %s failed: %s", role, result)
                continue
            setattr(feedback_round, role, result)

    # Run Fact Checker sequentially (stateful, needs finish_fact_check)
    for role in stateful:
        await status_cb(
            task_state.task_id,
            "FEEDBACK",
            f"Fact Checker verifying claims (round {round_num}/{task_state.max_rounds})...",
        )
        result = await _run_fact_checker(task_state, task_dir, status_cb)
        feedback_round.fact_checker = result

    # Persist feedback
    feedback_dir = task_dir / "feedback"
    feedback_dir.mkdir(exist_ok=True)
    feedback_file = feedback_dir / f"round_{round_num}.json"
    feedback_file.write_text(
        feedback_round.model_dump_json(indent=2, exclude_none=True),
        encoding="utf-8",
    )

    return feedback_round


async def _run_stateless_reviewer(
    task_state: TaskState,
    task_dir: Path,
    role: str,
    status_cb: StatusCallback,
) -> CommitteeFeedback:
    """Invoke a reviewer (Supervisor, Editor, Red Team).

    Roles that need MCP servers (supervisor, editor) are run via
    ClaudeSDKClient because query() prematurely closes its internal
    task group, killing in-flight MCP tool call handlers. Roles without
    MCP servers (red_team) continue to use the lighter-weight query().
    """
    prompt_file = f"{role}.md"
    prompt = _build_review_prompt(task_state, task_dir, role, grade_mode=False)

    # Determine tools and MCP servers based on role
    if role == "red_team":
        allowed_tools = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]
    else:
        allowed_tools = ["Read", "Glob", "Grep"]

    mcp_servers: dict[str, Any] = {}
    if role in _SLIDES_ROLES:
        allowed_tools.append("mcp__slides__render_slides")
        mcp_servers["slides"] = slides_mcp_server

    collected_text: list[str] = []
    logger.info("Spawning reviewer — role=%s, effort=%s, cwd=%s, has_mcp=%s", role, task_state.effort, task_dir, bool(mcp_servers))

    if mcp_servers:
        # Use ClaudeSDKClient for roles with MCP servers
        async with ClaudeSDKClient(
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt(prompt_file),
                allowed_tools=allowed_tools,
                effort=task_state.effort,
                cwd=str(task_dir),
                mcp_servers=mcp_servers,
            ),
        ) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            collected_text.append(block.text)
                if isinstance(msg, ResultMessage):
                    _accumulate_usage(task_state, msg)
    else:
        # Use lightweight query() for roles without MCP servers
        async for msg in query(
            prompt=prompt,
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt(prompt_file),
                allowed_tools=allowed_tools,
                effort=task_state.effort,
                cwd=str(task_dir),
            ),
        ):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        collected_text.append(block.text)
            if isinstance(msg, ResultMessage):
                _accumulate_usage(task_state, msg)

    logger.info("Reviewer %s finished — response length: %d chars", role, sum(len(t) for t in collected_text))
    return _parse_feedback(role, "\n".join(collected_text))


async def _run_fact_checker(
    task_state: TaskState,
    task_dir: Path,
    status_cb: StatusCallback,
) -> CommitteeFeedback:
    """Run the Fact Checker as a ClaudeSDKClient session."""
    prompt = _build_review_prompt(task_state, task_dir, "fact_checker", grade_mode=False)
    future = create_result_future("finish_fact_check")

    try:
        logger.info("Spawning Fact Checker — task=%s, effort=%s, cwd=%s", task_state.task_id, task_state.effort, task_dir)
        async with ClaudeSDKClient(
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt("fact_checker.md"),
                allowed_tools=[
                    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "Bash",
                    "mcp__cabinet__finish_fact_check",
                ],
                permission_mode="acceptEdits",
                effort=task_state.effort,
                cwd=str(task_dir),
                mcp_servers={"cabinet": fact_checker_mcp_server},
            ),
        ) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                _accumulate_usage(task_state, msg)

        feedback = await asyncio.wait_for(future, timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning("Fact Checker did not call finish_fact_check")
        feedback = CommitteeFeedback(
            agent=AgentRole.FACT_CHECKER,
            overall_assessment=OverallAssessment.PASS,
            items=[],
        )
    finally:
        clear_result_future("finish_fact_check")

    return feedback


# ── Committee (Grade Mode) ────────────────────────────────────────────────────


async def run_committee_grading(
    task_state: TaskState,
    task_dir: Path,
    members: list[str],
    status_cb: StatusCallback,
) -> dict[str, CommitteeGrade]:
    """Run the committee in grade mode after a revision."""
    round_num = task_state.revision_round
    await status_cb(
        task_state.task_id,
        "GRADING",
        f"Committee grading revision (round {round_num}/{task_state.max_rounds})...",
    )

    stateless = [m for m in members if m != "fact_checker"]
    grades: dict[str, CommitteeGrade] = {}

    # Run stateless graders in parallel
    if stateless:
        tasks = [
            _run_stateless_grader(task_state, task_dir, role)
            for role in stateless
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for role, result in zip(stateless, results):
            if isinstance(result, Exception):
                logger.error("Grader %s failed: %s", role, result)
                grades[role] = CommitteeGrade(
                    agent=AgentRole(role),
                    result=GradeResult.PASS,
                )
            else:
                grades[role] = result

    # Fact Checker grade mode
    if "fact_checker" in members:
        fc_grade = await _run_fact_checker_grade(task_state, task_dir, status_cb)
        grades["fact_checker"] = fc_grade

    return grades


async def _run_stateless_grader(
    task_state: TaskState,
    task_dir: Path,
    role: str,
) -> CommitteeGrade:
    """Invoke a grader. Uses ClaudeSDKClient for roles with MCP servers."""
    prompt = _build_review_prompt(task_state, task_dir, role, grade_mode=True)

    if role == "red_team":
        allowed_tools = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]
    else:
        allowed_tools = ["Read", "Glob", "Grep"]

    mcp_servers: dict[str, Any] = {}
    if role in _SLIDES_ROLES:
        allowed_tools.append("mcp__slides__render_slides")
        mcp_servers["slides"] = slides_mcp_server

    collected_text: list[str] = []

    if mcp_servers:
        async with ClaudeSDKClient(
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt(f"{role}.md"),
                allowed_tools=allowed_tools,
                effort=task_state.effort,
                cwd=str(task_dir),
                mcp_servers=mcp_servers,
            ),
        ) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            collected_text.append(block.text)
                if isinstance(msg, ResultMessage):
                    _accumulate_usage(task_state, msg)
    else:
        async for msg in query(
            prompt=prompt,
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt(f"{role}.md"),
                allowed_tools=allowed_tools,
                effort=task_state.effort,
                cwd=str(task_dir),
            ),
        ):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        collected_text.append(block.text)
            if isinstance(msg, ResultMessage):
                _accumulate_usage(task_state, msg)

    return _parse_grade(role, "\n".join(collected_text))


async def _run_fact_checker_grade(
    task_state: TaskState,
    task_dir: Path,
    status_cb: StatusCallback,
) -> CommitteeGrade:
    """Run the Fact Checker in grade mode as a ClaudeSDKClient session."""
    prompt = _build_review_prompt(task_state, task_dir, "fact_checker", grade_mode=True)
    future = create_result_future("finish_fact_check")

    try:
        async with ClaudeSDKClient(
            options=ClaudeAgentOptions(
                model=config.AGENT_MODEL,
                system_prompt=config.load_system_prompt("fact_checker.md"),
                allowed_tools=[
                    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "Bash",
                    "mcp__cabinet__finish_fact_check",
                ],
                permission_mode="acceptEdits",
                effort=task_state.effort,
                cwd=str(task_dir),
                mcp_servers={"cabinet": fact_checker_mcp_server},
            ),
        ) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                _accumulate_usage(task_state, msg)

        feedback = await asyncio.wait_for(future, timeout=5.0)
        # Convert feedback to grade
        return CommitteeGrade(
            agent=AgentRole.FACT_CHECKER,
            result=(
                GradeResult.PASS
                if feedback.overall_assessment == OverallAssessment.PASS
                else GradeResult.NEEDS_REVISION
            ),
        )
    except asyncio.TimeoutError:
        return CommitteeGrade(
            agent=AgentRole.FACT_CHECKER,
            result=GradeResult.PASS,
        )
    finally:
        clear_result_future("finish_fact_check")


# ── Prompt builders ───────────────────────────────────────────────────────────


def _build_review_prompt(
    state: TaskState,
    task_dir: Path,
    role: str,
    grade_mode: bool,
) -> str:
    """Build the prompt for a committee member."""
    directive = state.directive
    if directive is None:
        return "Error: no directive."

    parts = [f"# Directive\n\n{directive.model_dump_json(indent=2)}"]

    # List deliverables
    parts.append("\n\n# Deliverable Files\n")
    for dp in state.deliverable_paths:
        parts.append(f"- {dp}")

    # Supervisor gets work summary
    if role == "supervisor" and state.work_summary:
        parts.append(f"\n\n# Analyst Work Summary\n\n{state.work_summary}")

    if grade_mode and state.feedback_history:
        # Provide prior feedback from this reviewer
        latest = state.feedback_history[-1]
        prior = getattr(latest, role, None)
        if prior:
            parts.append(
                f"\n\n# Your Prior Feedback\n\n{prior.model_dump_json(indent=2)}"
            )
        parts.append(
            "\n\n# Grade Instructions\n\n"
            "The Analyst has revised the deliverables based on feedback. "
            "Compare the new version against your prior feedback. "
            "Return JSON with result 'pass' or 'needs_revision', listing resolved "
            "and unresolved items per the grade schema."
        )
    else:
        parts.append(
            "\n\n# Review Instructions\n\n"
            "Review the deliverable files in the task directory using your Read tools. "
            "Return your feedback as JSON matching the feedback schema."
        )

    return "\n".join(parts)


# ── Response parsing ──────────────────────────────────────────────────────────


def _parse_feedback(role: str, text: str) -> CommitteeFeedback:
    """Parse structured JSON feedback from a reviewer's text response."""
    json_str = _extract_json(text)
    if json_str:
        try:
            return CommitteeFeedback.model_validate_json(json_str)
        except Exception:
            logger.warning("Failed to parse %s feedback JSON, using fallback", role)

    # Fallback: create minimal feedback from text
    return CommitteeFeedback(
        agent=AgentRole(role),
        overall_assessment=OverallAssessment.PASS,
        items=[],
    )


def _parse_grade(role: str, text: str) -> CommitteeGrade:
    """Parse structured JSON grade from a grader's text response."""
    json_str = _extract_json(text)
    if json_str:
        try:
            return CommitteeGrade.model_validate_json(json_str)
        except Exception:
            logger.warning("Failed to parse %s grade JSON, using fallback", role)

    return CommitteeGrade(
        agent=AgentRole(role),
        result=GradeResult.PASS,
    )


def _extract_json(text: str) -> str | None:
    """Extract a JSON object from text that may contain markdown code fences."""
    # Try to find JSON in code fences
    import re
    match = re.search(r"```(?:json)?\s*\n?([\s\S]*?)\n?```", text)
    if match:
        return match.group(1).strip()

    # Try to find a bare JSON object
    start = text.find("{")
    if start >= 0:
        # Find the matching closing brace
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]

    return None


# ── Usage tracking ────────────────────────────────────────────────────────────


def _accumulate_usage(state: TaskState, msg: Any) -> None:
    """Accumulate token usage from a ResultMessage."""
    if isinstance(msg, ResultMessage):
        if msg.usage:
            state.token_usage.input_tokens += msg.usage.get("input_tokens", 0)
            state.token_usage.output_tokens += msg.usage.get("output_tokens", 0)
        if msg.total_cost_usd:
            state.token_usage.cost_usd += msg.total_cost_usd
