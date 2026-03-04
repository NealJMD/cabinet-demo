"""Integration tests for the pipeline.

Mocks the Agent SDK at the query/client boundary and injects scripted
responses to verify the full pipeline flow.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.models import (
    AnalystCompletion,
    CommitteeFeedback,
    Directive,
    DirectiveType,
    FeedbackRound,
    Importance,
    OverallAssessment,
    PipelineStage,
    TaskState,
    TokenUsage,
)
from src.scheduler.pipeline import (
    _extract_json,
    _parse_feedback,
    _parse_grade,
    _recover_analyst_completion,
)


class TestJsonExtraction:
    """Test JSON extraction from agent text responses."""

    def test_extract_from_code_fence(self) -> None:
        text = 'Some text\n```json\n{"key": "value"}\n```\nMore text'
        result = _extract_json(text)
        assert result is not None
        data = json.loads(result)
        assert data["key"] == "value"

    def test_extract_bare_json(self) -> None:
        text = 'Here is my response: {"agent": "supervisor", "result": "pass"}'
        result = _extract_json(text)
        assert result is not None
        data = json.loads(result)
        assert data["agent"] == "supervisor"

    def test_extract_nested_json(self) -> None:
        text = '{"outer": {"inner": "value"}, "list": [1, 2]}'
        result = _extract_json(text)
        assert result is not None
        data = json.loads(result)
        assert data["outer"]["inner"] == "value"

    def test_no_json_returns_none(self) -> None:
        text = "This is just plain text with no JSON"
        result = _extract_json(text)
        assert result is None


class TestFeedbackParsing:
    """Test parsing of committee feedback from text."""

    def test_parse_valid_feedback(self) -> None:
        text = json.dumps({
            "agent": "supervisor",
            "overall_assessment": "pass",
            "items": [],
        })
        feedback = _parse_feedback("supervisor", text)
        assert feedback.overall_assessment == OverallAssessment.PASS
        assert feedback.agent.value == "supervisor"

    def test_parse_feedback_with_items(self) -> None:
        text = json.dumps({
            "agent": "editor",
            "overall_assessment": "needs_revision",
            "items": [
                {
                    "severity": "major",
                    "category": "clarity",
                    "description": "Section 2 is unclear",
                    "location": "memo.md",
                    "recommendation": "Rewrite for clarity",
                }
            ],
        })
        feedback = _parse_feedback("editor", text)
        assert feedback.overall_assessment == OverallAssessment.NEEDS_REVISION
        assert len(feedback.items) == 1

    def test_parse_invalid_text_falls_back(self) -> None:
        text = "This is not JSON at all"
        feedback = _parse_feedback("supervisor", text)
        assert feedback.overall_assessment == OverallAssessment.PASS


class TestGradeParsing:
    """Test parsing of committee grades from text."""

    def test_parse_pass_grade(self) -> None:
        text = json.dumps({
            "agent": "supervisor",
            "result": "pass",
            "resolved_items": ["issue 1"],
            "unresolved_items": [],
        })
        grade = _parse_grade("supervisor", text)
        assert grade.result.value == "pass"

    def test_parse_needs_revision_grade(self) -> None:
        text = json.dumps({
            "agent": "editor",
            "result": "needs_revision",
            "resolved_items": [],
            "unresolved_items": [
                {"original_item": "clarity issue", "explanation": "still unclear"}
            ],
        })
        grade = _parse_grade("editor", text)
        assert grade.result.value == "needs_revision"
        assert len(grade.unresolved_items) == 1


class TestAnalystRecovery:
    """Test recovery of analyst completion from disk."""

    def test_recover_with_files(self, tmp_path: Path) -> None:
        deliverables = tmp_path / "deliverables"
        deliverables.mkdir()
        (deliverables / "memo.md").write_text("content")

        working = tmp_path / "working_files"
        working.mkdir()
        (working / "gen.py").write_text("code")

        completion = _recover_analyst_completion(tmp_path)
        assert "deliverables/memo.md" in completion.deliverable_paths
        assert "working_files/gen.py" in completion.working_file_paths

    def test_recover_empty_dir(self, tmp_path: Path) -> None:
        completion = _recover_analyst_completion(tmp_path)
        assert completion.deliverable_paths == []
        assert completion.working_file_paths == []
