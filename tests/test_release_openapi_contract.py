"""Tests for frozen OpenAPI structural compatibility, including title/description properties."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.openapi_contract_checks import compare_frozen_openapi

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reference-media" / "old-http-openapi.json"


def _document(schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "paths": {
            "/api/projects": {
                "get": {
                    "summary": "List projects",
                    "description": "operation description",
                    "parameters": [],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Track"}
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {"schemas": {"Track": schema}},
    }


def _schema() -> dict[str, Any]:
    return {
        "title": "Track",
        "description": "track schema annotation",
        "type": "object",
        "required": ["title"],
        "properties": {
            "title": {"type": "string", "description": "display title"},
            "description": {"type": "string", "title": "Description field"},
            "required": {"type": "boolean"},
        },
    }


def test_unchanged_schema_with_title_and_description_properties_passes() -> None:
    old = _document(_schema())
    new = copy.deepcopy(old)
    metrics = compare_frozen_openapi(old, new)
    assert metrics == {"frozen_operations": 1, "frozen_schemas": 1}


def test_removed_or_changed_title_and_description_properties_fail_closed() -> None:
    old = _document(_schema())

    removed_title = _document(_schema())
    del removed_title["components"]["schemas"]["Track"]["properties"]["title"]
    with pytest.raises(ReleaseAcceptanceError, match="missing key title"):
        compare_frozen_openapi(old, removed_title)

    removed_description = _document(_schema())
    del removed_description["components"]["schemas"]["Track"]["properties"]["description"]
    with pytest.raises(ReleaseAcceptanceError, match="missing key description"):
        compare_frozen_openapi(old, removed_description)

    changed_title = _document(_schema())
    changed_title["components"]["schemas"]["Track"]["properties"]["title"]["type"] = "integer"
    with pytest.raises(ReleaseAcceptanceError, match="contract drift"):
        compare_frozen_openapi(old, changed_title)

    changed_required_property = _document(_schema())
    changed_required_property["components"]["schemas"]["Track"]["properties"]["required"] = {
        "type": "string"
    }
    with pytest.raises(ReleaseAcceptanceError, match="contract drift"):
        compare_frozen_openapi(old, changed_required_property)


def test_schema_annotation_changes_still_pass_but_request_required_drift_fails() -> None:
    old = _document(_schema())
    relabeled = copy.deepcopy(old)
    schema = relabeled["components"]["schemas"]["Track"]
    schema["title"] = "Renamed annotation"
    schema["description"] = "updated annotation"
    schema["properties"]["title"]["description"] = "updated property annotation"
    relabeled["paths"]["/api/projects"]["get"]["description"] = "updated operation note"
    assert compare_frozen_openapi(old, relabeled)["frozen_schemas"] == 1

    request_old = {
        "paths": {},
        "components": {
            "schemas": {
                "UpdateProjectRequest": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                }
            }
        },
    }
    request_new = copy.deepcopy(request_old)
    request_new["components"]["schemas"]["UpdateProjectRequest"]["required"] = ["name"]
    with pytest.raises(ReleaseAcceptanceError, match="became required"):
        compare_frozen_openapi(request_old, request_new)


def test_real_frozen_fixture_detects_track_title_and_template_description_changes() -> None:
    old = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert compare_frozen_openapi(old, copy.deepcopy(old))["frozen_schemas"] == 51

    missing_title = copy.deepcopy(old)
    del missing_title["components"]["schemas"]["ProjectTrackInfo"]["properties"]["title"]
    with pytest.raises(ReleaseAcceptanceError, match="missing key title"):
        compare_frozen_openapi(old, missing_title)

    changed_description = copy.deepcopy(old)
    changed_description["components"]["schemas"]["TemplateSummaryResponse"]["properties"][
        "description"
    ]["type"] = "integer"
    with pytest.raises(ReleaseAcceptanceError, match="contract drift"):
        compare_frozen_openapi(old, changed_description)
