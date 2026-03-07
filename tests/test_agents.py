"""Agent invocation tests.

Verify that each agent type is configured with the correct
ClaudeAgentOptions: model, allowed_tools, effort, system prompt, etc.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from src.agents.analyst import ANALYST_TOOLS, build_analyst_options
from src.agents.committee import ROLE_TOOLS, build_reviewer_options
from src.agents.fact_checker import FACT_CHECKER_TOOLS, build_fact_checker_options

# Expected SystemPromptPreset structure when appending to claude_code base prompt
EXPECTED_PRESET = {
    "type": "preset",
    "preset": "claude_code",
    "append": "test prompt",
}


class TestAnalystOptions:
    def test_analyst_tools_include_finish_task(self) -> None:
        assert "mcp__cabinet__finish_task" in ANALYST_TOOLS

    def test_analyst_tools_include_render_slides(self) -> None:
        assert "mcp__slides__render_slides" in ANALYST_TOOLS

    def test_analyst_tools_include_bash(self) -> None:
        assert "Bash" in ANALYST_TOOLS

    def test_analyst_tools_include_web(self) -> None:
        assert "WebSearch" in ANALYST_TOOLS
        assert "WebFetch" in ANALYST_TOOLS

    @patch("src.agents.analyst.config.load_prompt", return_value="test prompt")
    def test_build_options_sets_effort(self, mock_load: None) -> None:
        opts = build_analyst_options(effort="max", task_dir="/tmp/test")
        assert opts.effort == "max"

    @patch("src.agents.analyst.config.load_prompt", return_value="test prompt")
    def test_build_options_sets_cwd(self, mock_load: None) -> None:
        opts = build_analyst_options(effort="high", task_dir="/tmp/mytask")
        assert opts.cwd == "/tmp/mytask"

    @patch("src.agents.analyst.config.load_prompt", return_value="test prompt")
    def test_build_options_sets_permission_mode(self, mock_load: None) -> None:
        opts = build_analyst_options(effort="high", task_dir="/tmp/test")
        assert opts.permission_mode == "acceptEdits"

    @patch("src.agents.analyst.config.load_prompt", return_value="test prompt")
    def test_build_options_appends_system_prompt(self, mock_load: None) -> None:
        opts = build_analyst_options(effort="high", task_dir="/tmp/test")
        assert opts.system_prompt == EXPECTED_PRESET


class TestReviewerOptions:
    def test_supervisor_is_readonly(self) -> None:
        tools = ROLE_TOOLS["supervisor"]
        assert "Read" in tools
        assert "Glob" in tools
        assert "Grep" in tools
        assert "Write" not in tools
        assert "Bash" not in tools

    def test_supervisor_no_render_slides(self) -> None:
        tools = ROLE_TOOLS["supervisor"]
        assert "mcp__slides__render_slides" not in tools

    def test_editor_is_readonly(self) -> None:
        tools = ROLE_TOOLS["editor"]
        assert "Write" not in tools
        assert "Bash" not in tools

    def test_editor_no_render_slides(self) -> None:
        tools = ROLE_TOOLS["editor"]
        assert "mcp__slides__render_slides" not in tools

    def test_red_team_no_render_slides(self) -> None:
        tools = ROLE_TOOLS["red_team"]
        assert "mcp__slides__render_slides" not in tools

    def test_red_team_has_web(self) -> None:
        tools = ROLE_TOOLS["red_team"]
        assert "WebSearch" in tools
        assert "WebFetch" in tools
        assert "Write" not in tools

    @patch("src.agents.committee.config.load_prompt", return_value="test prompt")
    def test_build_reviewer_options_supervisor(self, mock_load: None) -> None:
        opts = build_reviewer_options(role="supervisor", effort="high", task_dir="/tmp/t")
        assert opts.effort == "high"
        assert opts.cwd == "/tmp/t"
        assert "Read" in opts.allowed_tools
        assert "mcp__slides__render_slides" not in opts.allowed_tools
        # No MCP servers — reviewers use pre-rendered slides
        assert opts.mcp_servers is None or opts.mcp_servers == {}
        # Plain string system prompt (not SystemPromptPreset)
        assert opts.system_prompt == "test prompt"

    @patch("src.agents.committee.config.load_prompt", return_value="test prompt")
    def test_build_red_team_options(self, mock_load: None) -> None:
        opts = build_reviewer_options(role="red_team", effort="high", task_dir="/tmp/t")
        assert opts.mcp_servers is None or opts.mcp_servers == {}
        assert opts.system_prompt == "test prompt"


class TestFactCheckerOptions:
    def test_has_web_search(self) -> None:
        assert "WebSearch" in FACT_CHECKER_TOOLS
        assert "WebFetch" in FACT_CHECKER_TOOLS

    def test_has_bash(self) -> None:
        assert "Bash" in FACT_CHECKER_TOOLS

    def test_no_finish_tool(self) -> None:
        """Fact Checker is now a stateless query() — no MCP tools needed."""
        assert "mcp__cabinet__finish_fact_check" not in FACT_CHECKER_TOOLS

    def test_no_render_slides(self) -> None:
        assert "mcp__slides__render_slides" not in FACT_CHECKER_TOOLS

    @patch("src.agents.committee.config.load_prompt", return_value="test prompt")
    def test_build_options(self, mock_load: None) -> None:
        opts = build_fact_checker_options(effort="max", task_dir="/tmp/fc")
        assert opts.effort == "max"
        # No MCP servers — stateless query()
        assert opts.mcp_servers is None or opts.mcp_servers == {}
        # Plain string system prompt (not SystemPromptPreset)
        assert opts.system_prompt == "test prompt"
