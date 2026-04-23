"""Tests for the stage run-state service (#48)."""

from soccer import run_state


def test_public_surface_exported():
    """The import surface #48 promises must exist."""
    assert hasattr(run_state, "IneligibilityReason")
    assert hasattr(run_state, "CutInfo")
    assert hasattr(run_state, "StageRunState")
    assert callable(run_state.get_stage_run_state)
    assert callable(run_state.current_stage_for_league)
