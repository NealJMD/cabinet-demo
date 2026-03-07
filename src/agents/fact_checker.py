"""Fact Checker agent configuration.

The Fact Checker is now a stateless query() call like other committee
members. Its tool set and prompt are defined in committee.py alongside
the other reviewer roles.

This module re-exports the relevant constants for backward compatibility.
"""

from __future__ import annotations

from src.agents.committee import ROLE_TOOLS, build_reviewer_options

# Re-export for backward compatibility
FACT_CHECKER_TOOLS = ROLE_TOOLS["fact_checker"]


def build_fact_checker_options(
    effort: str,
    task_dir: str,
):
    """Build options for the Fact Checker (delegates to build_reviewer_options)."""
    return build_reviewer_options(role="fact_checker", effort=effort, task_dir=task_dir)
