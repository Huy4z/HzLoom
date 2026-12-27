import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from tools.development.gpu_changes import RENDER_PATH, requires_gpu

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "name",
    """
    async_png render_queue_runner render_speedup_policy renderer render_service render_manifest
    blender_driver blender_env blender_render_runner preview_service escape_hatch_service
    ffmpeg_encoder overlay overlay_artwork hud visual_components template_registry
    template_scene_contract audio pipeline process_control output_verification gpu_queue
    scene_source timeline_mapping
""".split(),
)
def test_render_modules(name: str) -> None:
    assert RENDER_PATH.match(f"src/hzloom/{name}.py")


@pytest.mark.parametrize(
    "path",
    [
        "src/hzloom/blender/sub.py",
        "templates/scene.blend",
        "uv.lock",
        "pyproject.toml",
        ".python-version",
        "src/hzloom/render_future/__init__.py",
    ],
)
def test_render_inputs(path: str) -> None:
    assert RENDER_PATH.match(path)


@pytest.mark.parametrize(
    "path",
    [
        "docs/renderer.py",
        "tests/test_async_png.py",
        "web/src/index.ts",
        "tools/renderer.py",
        "src/hzloom/ai_agent.py",
        "src/hzloom/renderer.py.bak",
        "other/uv.lock",
    ],
)
def test_unrelated_paths(path: str) -> None:
    assert not RENDER_PATH.match(path)


def test_workflow_uses_base_classifier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit() -> str:
        git("add", ".")
        git("-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-m", "test")
        return git("rev-parse", "HEAD")

    git("init")
    script = Path("tools/development/gpu_changes.py")
    script.parent.mkdir(parents=True)
    script.write_bytes((REPO / script).read_bytes())
    module = Path("src/hzloom/async_png.py")
    module.parent.mkdir(parents=True)
    module.write_text("pass")
    base = commit()
    version = Path(".python-version")
    version.write_text("3.14.4\n")
    bootstrap = commit()
    assert not requires_gpu(base)
    version.write_text("3.14.5\n")
    changed = commit()
    assert requires_gpu(base)
    assert requires_gpu(bootstrap)
    module.rename("docs with\nnewline")
    script.write_text("print('required=false')")
    renamed = commit()
    assert requires_gpu(changed)
    assert requires_gpu(renamed, changed) is False  # triple-dot diff of ancestor
    workflow = (REPO / ".github/workflows/ci.yml").read_text()
    block = workflow.split("id: rendering", 1)[1].split("run: |", 1)[1].split("\n      - ", 1)[0]
    output = tmp_path / "output"
    env = dict(os.environ, BASE_SHA=changed, RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output))
    subprocess.run(["bash", "-c", textwrap.dedent(block)], env=env, check=True)
    assert output.read_text().strip() == "required=true"
    with pytest.raises(subprocess.CalledProcessError):
        requires_gpu("missing-base")
