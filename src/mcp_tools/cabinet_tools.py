"""Custom MCP tools for Cloud Cabinet pipeline communication.

These tools are implemented using the Agent SDK's @tool decorator and run
as in-process MCP servers — no external server processes needed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import tool

from src.models import (
    AnalystCompletion,
    CommitteeFeedback,
    Directive,
    InboxMessage,
    InboxMessageType,
)

logger = logging.getLogger(__name__)

# ── Shared state ──────────────────────────────────────────────────────────────
# These are set by the Scheduler at startup so the tool functions can
# communicate back to the orchestrator.

_scheduler_ref: Any = None  # Will hold a reference to the Scheduler instance
_pending_results: dict[str, asyncio.Future] = {}


def set_scheduler(scheduler: Any) -> None:
    """Bind the scheduler instance so MCP tools can call back into it."""
    global _scheduler_ref
    _scheduler_ref = scheduler


def create_result_future(key: str) -> asyncio.Future:
    """Create a future that an MCP tool will resolve when called by an agent."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    _pending_results[key] = future
    return future


def get_result_future(key: str) -> asyncio.Future | None:
    return _pending_results.get(key)


def clear_result_future(key: str) -> None:
    _pending_results.pop(key, None)


# ── Consultant tools ─────────────────────────────────────────────────────────


@tool(
    "submit_directive",
    "Submit a work product directive to the Scheduler. Returns the assigned task_id.",
    {"directive": dict},
)
async def submit_directive(args: dict[str, Any]) -> dict[str, Any]:
    """Called by the Consultant to transmit a structured directive."""
    logger.info("submit_directive called with args: %s", json.dumps({k: type(v).__name__ for k, v in args.items()}))
    logger.debug("submit_directive raw args: %s", args)
    directive_data = args["directive"]
    if isinstance(directive_data, str):
        directive_data = json.loads(directive_data)
    directive = Directive.model_validate(directive_data)

    if _scheduler_ref is None:
        return _text("Error: Scheduler not initialized.")

    task_id = await _scheduler_ref.create_task(directive)
    return _text(f"Task created: {task_id}. The pipeline is now processing your request.")


@tool(
    "send_inbox_message",
    "Write a STOP or UPDATE message to the Scheduler's inbox.",
    {"message": dict},
)
async def send_inbox_message(args: dict[str, Any]) -> dict[str, Any]:
    """Called by the Consultant to halt or update an in-progress task."""
    logger.info("send_inbox_message called with args: %s", json.dumps({k: type(v).__name__ for k, v in args.items()}))
    logger.debug("send_inbox_message raw args: %s", args)
    msg_data = args["message"]
    if isinstance(msg_data, str):
        msg_data = json.loads(msg_data)
    inbox_msg = InboxMessage.model_validate(msg_data)

    if _scheduler_ref is None:
        return _text("Error: Scheduler not initialized.")

    workspace_dir = _scheduler_ref.workspace_dir
    inbox_dir = workspace_dir / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
    filepath = inbox_dir / f"{timestamp}.json"
    filepath.write_text(inbox_msg.model_dump_json(indent=2), encoding="utf-8")

    logger.info("Inbox message written: %s (%s)", filepath.name, inbox_msg.type)
    return _text(f"Message delivered to scheduler inbox: {inbox_msg.type} for task {inbox_msg.task_id}")


@tool(
    "check_task_status",
    "Poll the current stage and status of a running task.",
    {"task_id": str},
)
async def check_task_status(args: dict[str, Any]) -> dict[str, Any]:
    """Called by the Consultant to check pipeline progress."""
    logger.info("check_task_status called for task: %s", args.get("task_id"))
    task_id = args["task_id"]

    if _scheduler_ref is None:
        return _text("Error: Scheduler not initialized.")

    state = _scheduler_ref.get_task_state(task_id)
    if state is None:
        return _text(f"No task found with ID: {task_id}")

    info = {
        "task_id": state.task_id,
        "stage": state.stage.value,
        "revision_round": state.revision_round,
        "max_rounds": state.max_rounds,
        "stopped": state.stopped,
        "deliverable_paths": state.deliverable_paths,
        "error": state.error,
    }
    return _text(json.dumps(info, indent=2))


# ── Analyst tools ─────────────────────────────────────────────────────────────


@tool(
    "finish_task",
    "Signal that the Analyst has completed the task. Provide paths to all deliverables and working files.",
    {
        "deliverable_paths": list,
        "working_file_paths": list,
        "summary_path": str,
        "checkpoint_path": str,
    },
)
async def finish_task(args: dict[str, Any]) -> dict[str, Any]:
    """Called by the Analyst to signal task completion."""
    logger.info("finish_task called with args: %s", json.dumps({k: type(v).__name__ for k, v in args.items()}))
    logger.debug("finish_task raw args: %s", args)
    # The @tool decorator maps `list` to "type": "string" in JSON schema,
    # so the SDK may send list values as JSON-encoded strings.
    for key in ("deliverable_paths", "working_file_paths"):
        if isinstance(args.get(key), str):
            args[key] = json.loads(args[key])
    completion = AnalystCompletion.model_validate(args)
    logger.info("Analyst finished task: deliverables=%s", completion.deliverable_paths)

    # Resolve the pending future so the Scheduler can proceed
    future = get_result_future("finish_task")
    if future and not future.done():
        future.set_result(completion)

    return _text("Task completion acknowledged. Your deliverables have been received.")


# ── Fact Checker tools ────────────────────────────────────────────────────────


@tool(
    "finish_fact_check",
    "Signal that the Fact Checker has completed verification. Provide structured feedback JSON.",
    {"feedback": dict},
)
async def finish_fact_check(args: dict[str, Any]) -> dict[str, Any]:
    """Called by the Fact Checker to signal completion of verification."""
    logger.info("finish_fact_check called with args: %s", json.dumps({k: type(v).__name__ for k, v in args.items()}))
    logger.debug("finish_fact_check raw args: %s", args)
    feedback_data = args["feedback"]
    if isinstance(feedback_data, str):
        feedback_data = json.loads(feedback_data)
    feedback = CommitteeFeedback.model_validate(feedback_data)
    logger.info(
        "Fact Checker finished: assessment=%s, claims=%d",
        feedback.overall_assessment,
        len(feedback.fact_check_results or []),
    )

    future = get_result_future("finish_fact_check")
    if future and not future.done():
        future.set_result(feedback)

    return _text("Fact check completion acknowledged.")


# ── Slide rendering ──────────────────────────────────────────────────────────


def _find_libreoffice() -> str | None:
    """Locate the LibreOffice soffice binary on the system."""
    # Check PATH first
    soffice = shutil.which("soffice")
    if soffice:
        return soffice

    # macOS application bundle
    mac_path = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    if mac_path.exists():
        return str(mac_path)

    # Common Linux paths
    for path in ("/usr/bin/soffice", "/usr/local/bin/soffice"):
        if Path(path).exists():
            return path

    return None


@tool(
    "render_slides",
    (
        "Export PowerPoint (.pptx) slides as PNG images for visual review. "
        "Provide the ABSOLUTE path to the .pptx file. "
        "Returns the file paths of rendered slide images. "
        "After calling this tool, use the Read tool on each returned PNG path "
        "to visually inspect the slides."
    ),
    {"pptx_path": str},
)
async def render_slides(args: dict[str, Any]) -> dict[str, Any]:
    """Convert a PPTX file to individual PNG images, one per slide.

    Uses LibreOffice (headless) to convert PPTX → PDF, then pdftoppm
    (from poppler) to render each PDF page as a high-resolution PNG.
    """
    logger.info("render_slides called for: %s", args.get("pptx_path"))
    pptx_path = Path(args["pptx_path"])

    if not pptx_path.is_absolute():
        return _text(
            f"Error: Please provide an absolute path. Received: {pptx_path}\n"
            "Tip: Use the Glob tool to find the file first — it returns absolute paths."
        )

    if not pptx_path.exists():
        return _text(f"Error: File not found: {pptx_path}")

    if pptx_path.suffix.lower() != ".pptx":
        return _text(f"Error: Not a .pptx file: {pptx_path}")

    # Create output directory alongside the PPTX
    output_dir = pptx_path.parent / f"{pptx_path.stem}_slide_renders"
    output_dir.mkdir(parents=True, exist_ok=True)

    # ── Step 1: Find LibreOffice ──────────────────────────────────────
    soffice = _find_libreoffice()
    if not soffice:
        return _text(
            "Error: LibreOffice not found.\n"
            "Install it to enable slide rendering:\n"
            "  macOS:  brew install --cask libreoffice\n"
            "  Linux:  sudo apt install libreoffice\n"
        )

    # ── Step 2: PPTX → PDF ───────────────────────────────────────────
    try:
        result = subprocess.run(
            [
                soffice, "--headless", "--convert-to", "pdf",
                "--outdir", str(output_dir), str(pptx_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return _text("Error: LibreOffice timed out converting PPTX to PDF.")

    pdf_path = output_dir / f"{pptx_path.stem}.pdf"
    if result.returncode != 0 or not pdf_path.exists():
        return _text(
            f"Error converting PPTX to PDF.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    # ── Step 3: PDF → PNGs (one per page) ────────────────────────────
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return _text(
            "Error: pdftoppm not found (needed to render individual slides).\n"
            "Install poppler:\n"
            "  macOS:  brew install poppler\n"
            "  Linux:  sudo apt install poppler-utils\n"
        )

    slide_prefix = str(output_dir / "slide")
    try:
        result = subprocess.run(
            [pdftoppm, "-png", "-r", "200", str(pdf_path), slide_prefix],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return _text("Error: pdftoppm timed out rendering slides.")

    if result.returncode != 0:
        return _text(
            f"Error rendering PDF pages to PNG.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    # ── Step 4: Collect and return PNG paths ──────────────────────────
    png_files = sorted(output_dir.glob("slide-*.png"))
    if not png_files:
        return _text("Error: No slide images were generated. The PDF may be empty.")

    paths = [str(p) for p in png_files]
    logger.info("Rendered %d slides from %s", len(paths), pptx_path.name)

    return _text(
        f"Successfully rendered {len(paths)} slide(s) as PNG images:\n"
        + "\n".join(f"  {i+1}. {p}" for i, p in enumerate(paths))
        + "\n\nUse the Read tool on each path above to visually inspect the slides."
    )


# ── Helper ────────────────────────────────────────────────────────────────────


def _text(msg: str) -> dict[str, Any]:
    """Return MCP tool result with a text content block."""
    return {"content": [{"type": "text", "text": msg}]}
