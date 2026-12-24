"""Compatibility through the old project's HTTP and command-line entry points."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.cli import build_parser
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import is_valid_png_frame

FIXTURES = Path(__file__).parent / "fixtures" / "legacy"
PROJECTS = FIXTURES / "cases"


@pytest.fixture()
def legacy_client(tmp_path: Path) -> TestClient:
    root = tmp_path / "projects"
    shutil.copytree(PROJECTS, root)
    return TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )


def test_frozen_files_match_manifest() -> None:
    manifest = json.loads((FIXTURES / "MANIFEST.json").read_text())
    assert manifest["baseline_commit"].startswith("329f6f3")
    assert {
        path.relative_to(FIXTURES).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in PROJECTS.rglob("*")
        if path.is_file()
    } == manifest["files"]


def test_minimal_draft_fills_defaults_and_saves(legacy_client: TestClient) -> None:
    url = "/api/projects/legacy-draft-minimal"
    data = legacy_client.get(url).json()
    assert (data["schema_version"], data["version"], data["status"]) == ("1.0", 1, "draft")
    assert data["template_id"] == "cyber-hud"
    assert data["uses_default_music_icon"]
    assert legacy_client.patch(url, json={"name": "Renamed draft"}).status_code == 200
    assert legacy_client.get(url).json()["name"] == "Renamed draft"


def test_old_materials_analysis_and_notes_are_readable(legacy_client: TestClient) -> None:
    project_id = "legacy-analyzed"
    url = f"/api/projects/{project_id}"
    response = legacy_client.get(url)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "analyzed"
    for asset, suffix in [("audio", ".wav"), ("cover", ".png"), ("background", ".png")]:
        path = next((PROJECTS / project_id / "inputs").glob(f"{asset}*{suffix}"))
        download = legacy_client.get(data["asset_urls"][asset])
        assert download.status_code == 200
        assert download.content == path.read_bytes()
    assert legacy_client.get(f"{url}/audio-features").json()["num_frames"] == 30
    assert legacy_client.get(f"{url}/notes").status_code == 200


def test_archived_project_can_be_found_with_filter(legacy_client: TestClient) -> None:
    def ids(path: str) -> set[str]:
        return {project["project_id"] for project in legacy_client.get(path).json()["items"]}

    assert "legacy-archived" not in ids("/api/projects")
    assert "legacy-archived" in ids("/api/projects?include_archived=true")
    assert (
        legacy_client.get("/api/projects/legacy-archived").json()["template_id"] == "anime-ambient"
    )


def test_existing_hand_edit_is_protected(legacy_client: TestClient) -> None:
    url = "/api/projects/legacy-manual-scene/escape-hatch"
    status = legacy_client.get(url).json()
    assert status["exists"] and status["is_custom_edited"]
    assert status["use_custom_scene_for_render"]
    scene = Path(status["scene_blend_abspath"])
    before = scene.read_bytes()
    assert before == (PROJECTS / "legacy-manual-scene/scene.blend").read_bytes()
    assert legacy_client.post(f"{url}/export").status_code == 409
    assert legacy_client.post(f"{url}/reassemble", json={"confirm": False}).status_code == 400
    assert scene.read_bytes() == before


def test_interrupted_export_detects_complete_and_missing_frames(
    legacy_client: TestClient,
) -> None:
    url = "/api/projects/legacy-partial-render"
    state = legacy_client.get(f"{url}/render").json()["render_state"]
    assert (state["status"], state["completed_frames"], state["total_frames"]) == (
        "cancelled",
        3,
        30,
    )
    frames = PROJECTS / "legacy-partial-render" / state["frames_dir_relpath"]
    assert {path.name for path in frames.glob("*.png") if is_valid_png_frame(path)} == {
        "frame_00001.png",
        "frame_00002.png",
        "frame_00003.png",
    }
    with Image.open(frames / "frame_00001.png") as image:
        image.load()
    response = legacy_client.post(f"{url}/steps/encode/rerun", json={"preset": "1080p30"})
    assert response.status_code == 400
    assert "missing 27 valid PNG frames" in response.json()["detail"]


def test_built_in_template_listing_and_cli_are_compatible(legacy_client: TestClient) -> None:
    response = legacy_client.get("/api/templates")
    assert response.status_code == 200
    assert {"cyber-hud", "anime-ambient"} <= {
        item["template_id"] for item in response.json()["items"]
    }
    parser = build_parser()
    gpu = parser.parse_args(["gpu-check"])
    assert gpu.command == "gpu-check"
    preview = parser.parse_args(["preview", "test.wav"])
    assert (preview.command, preview.width, preview.height, preview.fps) == (
        "preview",
        1920,
        1080,
        60,
    )


def test_old_openapi_operations_keep_their_statuses(legacy_client: TestClient) -> None:
    recorded = FIXTURES.parent / "reference-media" / "old-http-openapi.json"
    old = json.loads(recorded.read_text())["paths"]
    new = legacy_client.get("/openapi.json").json()["paths"]
    for path, methods in old.items():
        for method, operation in methods.items():
            assert set(operation["responses"]) <= set(new[path][method]["responses"]), (
                method,
                path,
            )
