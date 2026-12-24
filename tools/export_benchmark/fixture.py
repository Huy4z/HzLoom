"""Build a fixed workbench project from an installed nonmusical speaker test sample."""

import argparse
import subprocess
from pathlib import Path

from hzloom.project_models import CreateProjectRequest
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore

SOURCE = Path("/usr/share/sounds/freedesktop/stereo/audio-test-signal.oga")


def build_fixture(root: Path, duration: float, source: Path) -> str:
    root.mkdir(parents=True)
    wav = root / "signal.wav"
    # Repeat the existing speaker-test sound, alternating audible and quiet sections.
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-stream_loop",
            "-1",
            "-i",
            str(source),
            "-af",
            "volume=if(lt(mod(t\\,4)\\,2)\\,0.8\\,0.08):eval=frame",
            "-t",
            str(duration),
            "-ar",
            "48000",
            "-ac",
            "2",
            str(wav),
        ],
        check=True,
    )
    service = ProjectService(store=FilesystemProjectStore(root / "projects"))
    project = service.create_project(
        CreateProjectRequest(name="Export benchmark", template_id="cyber-hud")
    )
    service.upload_assets(
        project.project_id,
        audio=UploadedPayload(filename="signal.wav", data=wav.read_bytes()),
        auto_analyze=True,
    )
    (root / "project-id").write_text(project.project_id)
    return project.project_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("duration", type=float)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    build_fixture(args.directory, args.duration, args.source)


if __name__ == "__main__":
    main()
