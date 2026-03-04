"""WebSocket and HTTP endpoints for the chat interface.

Relays messages between the browser and the Consultant agent.
No business logic — just message routing and file serving.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse

from src import config
from src.agents.consultant import ConsultantSession

logger = logging.getLogger(__name__)

router = APIRouter()

# Shared state — initialized by main.py
_consultant: ConsultantSession | None = None
_status_messages: list[dict[str, Any]] = []
_connected_websockets: list[WebSocket] = []


def set_consultant(consultant: ConsultantSession) -> None:
    global _consultant
    _consultant = consultant


async def broadcast_status(task_id: str, stage: str, message: str) -> None:
    """Broadcast a status update to all connected WebSocket clients."""
    update = {
        "type": "status_update",
        "content": f"[{stage}] {message}",
        "task_id": task_id,
    }
    _status_messages.append(update)

    disconnected = []
    for ws in _connected_websockets:
        try:
            await ws.send_json(update)
        except Exception:
            disconnected.append(ws)

    for ws in disconnected:
        _connected_websockets.remove(ws)


@router.get("/")
async def serve_chat_page() -> HTMLResponse:
    """Serve the main chat interface."""
    static_dir = Path(__file__).parent / "static"
    index_file = static_dir / "index.html"
    content = index_file.read_text(encoding="utf-8")
    return HTMLResponse(content=content)


@router.get("/download/{task_id}/{file_path:path}")
async def download_file(task_id: str, file_path: str) -> FileResponse:
    """Serve a deliverable file for download."""
    full_path = config.TASKS_DIR / task_id / file_path
    if not full_path.exists() or not full_path.is_file():
        return HTMLResponse(content="File not found", status_code=404)
    return FileResponse(
        path=full_path,
        filename=full_path.name,
        media_type="application/octet-stream",
    )


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Handle WebSocket connections for real-time chat."""
    await websocket.accept()
    _connected_websockets.append(websocket)
    logger.info("WebSocket client connected")

    try:
        while True:
            data = await websocket.receive_text()
            message = json.loads(data)

            if message.get("type") == "user_message":
                content = message.get("content", "")
                attachments = message.get("attachments", [])

                if not content.strip():
                    continue

                # Handle file attachments
                if attachments:
                    content += "\n\n[Attached files: " + ", ".join(attachments) + "]"

                # Stream response from Consultant
                if _consultant is None:
                    await websocket.send_json({
                        "type": "assistant_message",
                        "content": "Error: Consultant not initialized.",
                    })
                    continue

                response_parts: list[str] = []
                try:
                    async for text_chunk in _consultant.send_message(content):
                        response_parts.append(text_chunk)
                        # Send partial updates
                        await websocket.send_json({
                            "type": "assistant_message_chunk",
                            "content": text_chunk,
                        })
                except Exception:
                    logger.exception("Consultant error")
                    response_parts.append("\n\n[An error occurred while processing your request.]")

                # Send final complete message
                full_response = "".join(response_parts)
                await websocket.send_json({
                    "type": "assistant_message",
                    "content": full_response,
                })

                # Check if there are deliverable files to include
                # The Consultant's response may reference task deliverables
                # We send file info separately if the Scheduler has completed a task
                from src.mcp_tools.cabinet_tools import _scheduler_ref
                if _scheduler_ref:
                    for state in _scheduler_ref._task_states.values():
                        if state.stage.value == "COMPLETE" and state.deliverable_paths:
                            files = [
                                {
                                    "name": Path(p).name,
                                    "url": f"/download/{state.task_id}/{p}",
                                }
                                for p in state.deliverable_paths
                            ]
                            await websocket.send_json({
                                "type": "deliverable",
                                "content": "Deliverable files are ready for download.",
                                "files": files,
                                "task_id": state.task_id,
                            })

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    finally:
        if websocket in _connected_websockets:
            _connected_websockets.remove(websocket)
