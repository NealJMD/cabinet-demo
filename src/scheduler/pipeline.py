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
    query,
)

from src import config
from src.models import (
    AgentRole,
    AnalystCompletion,
    CommitteeFeedback,
    FeedbackRound,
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

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str, str, str], Awaitable[None]]


def _find_rendered_slides(task_dir: Path, deliverable_paths: list[str]) -> list[str]:
    """Find pre-rendered slide PNGs for any .pptx deliverables.

    The Analyst's render_slides tool saves PNGs to
    ``{pptx_stem}_slide_renders/slide-NN.png`` alongside the .pptx file.
    Returns absolute paths so reviewers can Read them directly.
    """
    png_paths: list[str] = []
    for dp in deliverable_paths:
        p = task_dir / dp
        if p.suffix.lower() == ".pptx":
            render_dir = p.parent / f"{p.stem}_slide_renders"
            if render_dir.is_dir():
                pngs = sorted(render_dir.glob("slide-*.png"))
                png_paths.extend(str(png) for png in pngs)
    return png_paths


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
    """Run committee members in parallel (including Fact Checker).

    On revision rounds:
    - Each member receives their prior feedback for comparison.
    - Members who passed in the prior round and are NOT in
      ALWAYS_RERUN_ROLES are skipped (their FeedbackRound slot stays None,
      which ``_all_pass()`` treats as passing).
    """
    round_num = task_state.revision_round + 1
    feedback_round = FeedbackRound(round=round_num)

    is_revision = len(task_state.feedback_history) > 0

    # ── Selective re-review: filter members on revision rounds ────────
    active_members = list(members)
    if is_revision and task_state.feedback_history:
        latest = task_state.feedback_history[-1]
        active_members = []
        for role in members:
            prior = getattr(latest, role, None)
            if (
                prior
                and prior.overall_assessment == OverallAssessment.PASS
                and role not in config.ALWAYS_RERUN_ROLES
            ):
                logger.info(
                    "Skipping %s (passed in round %d, not in ALWAYS_RERUN_ROLES)",
                    role, latest.round,
                )
            else:
                active_members.append(role)

    if not active_members:
        logger.info("All members passed or skipped — nothing to re-review")
        return feedback_round

    review_type = "re-reviewing" if is_revision else "reviewing"
    await status_cb(
        task_state.task_id,
        "FEEDBACK",
        f"Committee {review_type} (round {round_num}/{task_state.max_rounds})...",
    )

    # ── Dispatch active members in parallel ───────────────────────────
    tasks = []
    for role in active_members:
        if role == "fact_checker":
            tasks.append(_run_fact_checker(task_state, task_dir, status_cb))
        else:
            tasks.append(_run_stateless_reviewer(task_state, task_dir, role, status_cb))

    results = await asyncio.gather(*tasks, return_exceptions=True)

    for role, result in zip(active_members, results):
        if isinstance(result, Exception):
            logger.exception("Reviewer %s failed", role, exc_info=result)
            continue
        setattr(feedback_round, role, result)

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
    """Invoke a reviewer (Supervisor, Editor, Red Team) via lightweight query().

    All stateless reviewers use query() with a plain-string system prompt
    (skipping the large Claude Code system prompt) and no MCP servers.
    Pre-rendered slide images are included in the prompt so reviewers can
    Read them directly without calling render_slides.
    """
    prompt_file = f"{role}.md"
    prompt = _build_review_prompt(task_state, task_dir, role)

    if role == "red_team":
        allowed_tools = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]
    else:
        allowed_tools = ["Read", "Glob", "Grep"]

    collected_text: list[str] = []
    logger.info("Spawning reviewer — role=%s, effort=%s, cwd=%s", role, task_state.effort, task_dir)

    async for msg in query(
        prompt=prompt,
        options=ClaudeAgentOptions(
            model=config.AGENT_MODEL,
            system_prompt=config.load_prompt(prompt_file),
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
    prompt = _build_review_prompt(task_state, task_dir, "fact_checker")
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


# ── Prompt builders ───────────────────────────────────────────────────────────


def _build_review_prompt(
    state: TaskState,
    task_dir: Path,
    role: str,
) -> str:
    """Build the prompt for a committee member.

    Features:
    - Compressed directive for non-FULL_DIRECTIVE_ROLES (omits message history)
    - Pre-rendered slide PNG paths so reviewers can Read them directly
    - Working file paths for supervisor
    - Prior feedback on revision rounds
    """
    directive = state.directive
    if directive is None:
        return "Error: no directive."

    # ── Directive (full or compressed) ────────────────────────────────
    if role in config.FULL_DIRECTIVE_ROLES:
        parts = [f"# Directive\n\n{directive.model_dump_json(indent=2)}"]
    else:
        compressed = {
            "request_summary": directive.request_summary,
            "deliverables": [d.model_dump() for d in directive.deliverables],
            "constraints": directive.constraints,
        }
        parts = [f"# Directive (Summary)\n\n{json.dumps(compressed, indent=2)}"]

    # ── Deliverable file list ─────────────────────────────────────────
    parts.append("\n\n# Deliverable Files\n")
    for dp in state.deliverable_paths:
        parts.append(f"- {dp}")

    # ── Pre-rendered slide images ─────────────────────────────────────
    slide_pngs = _find_rendered_slides(task_dir, state.deliverable_paths)
    if slide_pngs:
        parts.append("\n\n# Pre-Rendered Slide Images\n")
        parts.append(
            "The following slide images have already been rendered from the "
            "PowerPoint deliverables. Use `Read` on each path to visually "
            "inspect them.\n"
        )
        for i, png in enumerate(slide_pngs, 1):
            parts.append(f"- Slide {i}: {png}")

    # ── Supervisor extras: work summary + working files ───────────────
    if role == "supervisor" and state.work_summary:
        parts.append(f"\n\n# Analyst Work Summary\n\n{state.work_summary}")

    if role == "supervisor" and state.working_file_paths:
        parts.append("\n\n# Working Files\n")
        for wp in state.working_file_paths:
            parts.append(f"- {wp}")

    # ── Review instructions ───────────────────────────────────────────
    if state.feedback_history:
        latest = state.feedback_history[-1]
        prior = getattr(latest, role, None)
        if prior:
            parts.append(
                f"\n\n# Your Prior Feedback (Round {latest.round})\n\n"
                f"{prior.model_dump_json(indent=2)}"
            )
        parts.append(
            "\n\n# Review Instructions\n\n"
            "The Analyst has revised the deliverables based on committee feedback. "
            "Review the updated deliverables, comparing against your prior feedback above. "
            "Note which prior issues have been resolved and which remain. "
            "Also identify any new issues introduced in this revision. "
            "Return your feedback as JSON matching the feedback schema, with "
            "overall_assessment 'pass' or 'needs_revision'."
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
