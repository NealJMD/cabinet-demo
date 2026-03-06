"""FastAPI application entry point for Cloud Cabinet Local Demo.

Wires together the Consultant, Scheduler, MCP tools, and chat interface.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from src import config

# The Agent SDK refuses to launch inside another Claude Code session.
# Unset the sentinel env var so it can run standalone.
os.environ.pop("CLAUDECODE", None)
from src.agents.consultant import ConsultantSession
from src.chat.router import broadcast_status, router, set_consultant
from src.mcp_tools.cabinet_tools import set_scheduler
from src.scheduler.scheduler import Scheduler

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Suppress noisy WebSocket keepalive pings and uvicorn access logs
# while keeping application-level logs at the configured level.
for _noisy_logger in ("websockets", "websockets.client", "websockets.server",
                       "uvicorn.access", "httpcore", "httpx"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

# ── Shared instances ──────────────────────────────────────────────────────────

scheduler: Scheduler | None = None
consultant: ConsultantSession | None = None


# ── Lifespan ──────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown."""
    global scheduler, consultant

    # Ensure workspace directories exist
    config.ensure_dirs()

    # Initialize Scheduler with status callback
    scheduler = Scheduler(
        workspace_dir=config.WORKSPACE_DIR,
        status_callback=broadcast_status,
    )

    # Bind scheduler to MCP tools so they can call back
    set_scheduler(scheduler)

    # Initialize Consultant (connects lazily on first message)
    consultant = ConsultantSession()
    set_consultant(consultant)

    logger.info(
        "Cloud Cabinet started — model=%s, port=%d, workspace=%s",
        config.AGENT_MODEL,
        config.PORT,
        config.WORKSPACE_DIR,
    )
    logger.info("Chat UI available at http://localhost:%d", config.PORT)

    yield

    # Shutdown
    if consultant:
        await consultant.stop()
    logger.info("Cloud Cabinet shut down")


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Cloud Cabinet Local Demo",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(router)


def main() -> None:
    """Run the application."""
    uvicorn.run(
        "src.main:app",
        host="0.0.0.0",
        port=config.PORT,
        reload=False,
        log_level=config.LOG_LEVEL.lower(),
    )


if __name__ == "__main__":
    main()
