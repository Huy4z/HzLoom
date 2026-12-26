"""Unit tests for Blender action-report parsing and slotted-action validation."""

from __future__ import annotations

import json

import pytest

from tools.release_acceptance.blender_actions import (
    parse_marker_json,
    slotted_action_summary,
)
from tools.release_acceptance.errors import ReleaseAcceptanceError


def _report() -> dict[str, object]:
    return {
        "blender_version": "5.1.2",
        "actions": [
            {
                "name": "HZ_Acceptance_Slotted_MarkerAction",
                "slots": [{"identifier": "OBSlotted", "target_id_type": "OBJECT"}],
                "layers": [
                    [
                        {
                            "type": "KEYFRAME",
                            "channelbags": [{"slot": "OBSlotted", "fcurves": 3}],
                        }
                    ]
                ],
            }
        ],
    }


def test_parse_marker_json_extracts_report_and_rejects_missing_marker() -> None:
    stdout = "noise\n__HZLOOM_ACTION_REPORT__=" + json.dumps(_report()) + "\n"
    parsed = parse_marker_json(stdout, "__HZLOOM_ACTION_REPORT__=")
    assert parsed["blender_version"] == "5.1.2"
    with pytest.raises(ReleaseAcceptanceError, match="marker missing"):
        parse_marker_json("no payload\n", "__HZLOOM_ACTION_REPORT__=")
    with pytest.raises(ReleaseAcceptanceError, match="invalid JSON"):
        parse_marker_json("__HZLOOM_ACTION_REPORT__={broken\n", "__HZLOOM_ACTION_REPORT__=")


def test_slotted_action_summary_requires_slot_layers_and_curves() -> None:
    summary = slotted_action_summary(_report())
    assert summary["slotted_action_count"] == 1
    assert summary["total_fcurves"] == 3
    assert summary["actions"][0]["name"] == "HZ_Acceptance_Slotted_MarkerAction"

    no_actions = {"blender_version": "5.1.2", "actions": []}
    with pytest.raises(ReleaseAcceptanceError, match="slotted action"):
        slotted_action_summary(no_actions)
    legacy_flat = {
        "actions": [{"name": "flat", "slots": [], "layers": []}],
    }
    with pytest.raises(ReleaseAcceptanceError, match="slotted action"):
        slotted_action_summary(legacy_flat)
