"""WebSocket and HTTP endpoint tests.

Tests the chat interface endpoints for proper message routing
and file serving.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.chat.router import broadcast_status, set_consultant
from src.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


class TestHTTPEndpoints:
    def test_serve_chat_page(self, client: TestClient) -> None:
        response = client.get("/")
        assert response.status_code == 200
        assert "Cloud Cabinet" in response.text

    def test_download_nonexistent_file(self, client: TestClient) -> None:
        response = client.get("/download/fake-task/deliverables/fake.md")
        assert response.status_code == 404


class TestBroadcastStatus:
    async def test_broadcast_accumulates_messages(self) -> None:
        from src.chat.router import _status_messages
        initial_count = len(_status_messages)
        await broadcast_status("test-001", "ANALYSIS", "Working...")
        assert len(_status_messages) == initial_count + 1
        msg = _status_messages[-1]
        assert msg["type"] == "status_update"
        assert "ANALYSIS" in msg["content"]


class TestModels:
    """Quick validation of model imports and construction."""

    def test_directive_validates(self) -> None:
        from src.models import Directive
        d = Directive(
            type="standard",
            importance="normal",
            request_summary="Test",
            deliverables=[{"description": "doc", "format": "md", "filename": "d.md"}],
        )
        assert d.type.value == "standard"

    def test_task_state_defaults(self) -> None:
        from src.models import TaskState
        s = TaskState(task_id="test-001")
        assert s.stage.value == "INTAKE"
        assert s.revision_round == 0
        assert s.token_usage.cost_usd == 0.0

    def test_feedback_round(self) -> None:
        from src.models import CommitteeFeedback, FeedbackRound
        f = FeedbackRound(
            round=1,
            supervisor=CommitteeFeedback(
                agent="supervisor",
                overall_assessment="pass",
            ),
        )
        assert f.supervisor is not None
        assert f.editor is None
