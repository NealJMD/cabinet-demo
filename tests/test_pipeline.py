"""Integration tests for the pipeline.

Mocks the Agent SDK at the query/client boundary and injects scripted
responses to verify the full pipeline flow.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.models import (
    CommitteeFeedback,
    Directive,
    DirectiveType,
    FeedbackRound,
    Importance,
    OverallAssessment,
    TaskState,
)
from src.scheduler.pipeline import (
    _build_review_prompt,
    _extract_json,
    _find_rendered_slides,
    _parse_feedback,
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


class TestFindRenderedSlides:
    """Test discovery of pre-rendered slide PNGs on disk."""

    def test_finds_pngs_for_pptx(self, tmp_path: Path) -> None:
        deliverables = tmp_path / "deliverables"
        deliverables.mkdir()
        (deliverables / "deck.pptx").write_bytes(b"fake pptx")
        render_dir = deliverables / "deck_slide_renders"
        render_dir.mkdir()
        (render_dir / "slide-01.png").write_bytes(b"png1")
        (render_dir / "slide-02.png").write_bytes(b"png2")

        result = _find_rendered_slides(tmp_path, ["deliverables/deck.pptx"])
        assert len(result) == 2
        assert "slide-01.png" in result[0]
        assert "slide-02.png" in result[1]

    def test_ignores_non_pptx(self, tmp_path: Path) -> None:
        deliverables = tmp_path / "deliverables"
        deliverables.mkdir()
        (deliverables / "memo.md").write_text("content")

        result = _find_rendered_slides(tmp_path, ["deliverables/memo.md"])
        assert result == []

    def test_empty_when_no_renders(self, tmp_path: Path) -> None:
        deliverables = tmp_path / "deliverables"
        deliverables.mkdir()
        (deliverables / "deck.pptx").write_bytes(b"fake pptx")
        # No _slide_renders directory

        result = _find_rendered_slides(tmp_path, ["deliverables/deck.pptx"])
        assert result == []


class TestCompressedDirective:
    """Test that non-FULL_DIRECTIVE_ROLES get compressed directives."""

    @pytest.fixture
    def state_with_history(self) -> TaskState:
        return TaskState(
            task_id="test-001",
            directive=Directive(
                type=DirectiveType.STANDARD,
                importance=Importance.NORMAL,
                request_summary="Test summary",
                deliverables=[
                    {"description": "memo", "format": "md", "filename": "memo.md"}
                ],
                constraints=["Max 5 pages"],
                user_message_history=[
                    {"role": "user", "content": "A long user message with lots of context..."}
                ],
            ),
            deliverable_paths=["deliverables/memo.md"],
        )

    def test_supervisor_gets_full_directive(self, state_with_history: TaskState, tmp_path: Path) -> None:
        prompt = _build_review_prompt(state_with_history, tmp_path, "supervisor")
        assert "user_message_history" in prompt
        assert "# Directive\n" in prompt

    def test_editor_gets_compressed_directive(self, state_with_history: TaskState, tmp_path: Path) -> None:
        prompt = _build_review_prompt(state_with_history, tmp_path, "editor")
        assert "user_message_history" not in prompt
        assert "# Directive (Summary)" in prompt
        assert "Test summary" in prompt
        assert "Max 5 pages" in prompt

    def test_red_team_gets_compressed_directive(self, state_with_history: TaskState, tmp_path: Path) -> None:
        prompt = _build_review_prompt(state_with_history, tmp_path, "red_team")
        assert "user_message_history" not in prompt
        assert "# Directive (Summary)" in prompt


class TestSelectiveReReview:
    """Test that _all_pass treats skipped (None) members as passing."""

    def test_skipped_member_treated_as_pass(self) -> None:
        from src.scheduler.scheduler import Scheduler
        scheduler = Scheduler.__new__(Scheduler)
        feedback = FeedbackRound(
            round=2,
            supervisor=None,  # skipped (passed prior round)
            editor=CommitteeFeedback(
                agent="editor",
                overall_assessment=OverallAssessment.PASS,
            ),
        )
        assert scheduler._all_pass(feedback, ["supervisor", "editor"]) is True

    def test_skipped_member_with_failing_member(self) -> None:
        from src.scheduler.scheduler import Scheduler
        scheduler = Scheduler.__new__(Scheduler)
        feedback = FeedbackRound(
            round=2,
            supervisor=None,  # skipped
            editor=CommitteeFeedback(
                agent="editor",
                overall_assessment=OverallAssessment.NEEDS_REVISION,
            ),
        )
        assert scheduler._all_pass(feedback, ["supervisor", "editor"]) is False
