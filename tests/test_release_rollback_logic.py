"""Tests for rollback drill edit-preservation verification and fail-closed behavior."""

from __future__ import annotations

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.rollback_drill import (
    collect_edit_values,
    verify_preserved_edits,
)


def _snapshot() -> dict[str, object]:
    return {
        "name": "Rollback Edited Analyzed",
        "track": {"title": "Rollback Title", "artist": "Rollback Artist"},
        "visual_components": {
            "spectrum": {"style": "bars", "primary_color": "#22DDAA"},
            "text_overlay": {"title": "Keep Title"},
        },
        "notes": "# Rollback Notes\nKeep this.\n",
    }


def test_collect_edit_values_resolves_dotted_paths_and_missing_paths() -> None:
    snapshot = _snapshot()
    edits = collect_edit_values(
        snapshot,
        ["name", "track.title", "visual_components.spectrum.style", "notes", "absent.field"],
    )
    assert edits[0] == {"path": "name", "value": "Rollback Edited Analyzed"}
    assert edits[2] == {"path": "visual_components.spectrum.style", "value": "bars"}
    assert edits[4]["value"] is None


def test_verify_preserved_edits_accepts_intact_edits_and_reports_mismatches() -> None:
    expected = {
        "project_id": "legacy-analyzed",
        "edits": collect_edit_values(_snapshot(), ["name", "track.title", "notes"]),
        "notes": "# Rollback Notes\nKeep this.\n",
    }
    actual_detail = _snapshot()
    actual_notes = "# Rollback Notes\nKeep this.\n"
    verify_preserved_edits(expected, actual_detail, actual_notes)

    broken = dict(actual_detail)
    broken["name"] = "Lost Edit"
    with pytest.raises(ReleaseAcceptanceError, match="rollback edits not preserved"):
        verify_preserved_edits(expected, broken, actual_notes)
    with pytest.raises(ReleaseAcceptanceError, match="rollback notes"):
        verify_preserved_edits(expected, actual_detail, "notes lost")


def test_verify_preserved_edits_checks_tracked_edit_and_notes_versions() -> None:
    project = _snapshot()
    project["edit_version"] = 4
    expected = {
        "project_id": "legacy-analyzed",
        "edits": collect_edit_values(project, ["name", "track.title"]),
        "notes": "# Rollback Notes\nKeep this.\n",
        "edit_version": 4,
        "notes_version": 3,
    }
    verify_preserved_edits(
        expected,
        project,
        "# Rollback Notes\nKeep this.\n",
        actual_notes_version=3,
    )

    reset_edit = {**project, "edit_version": 1}
    with pytest.raises(ReleaseAcceptanceError, match="edit_version not preserved"):
        verify_preserved_edits(
            expected,
            reset_edit,
            "# Rollback Notes\nKeep this.\n",
            actual_notes_version=3,
        )
    with pytest.raises(ReleaseAcceptanceError, match="notes_version not preserved"):
        verify_preserved_edits(
            expected,
            project,
            "# Rollback Notes\nKeep this.\n",
            actual_notes_version=1,
        )
