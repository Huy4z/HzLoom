"""Install the staged-only hook without altering shared Git settings."""

import subprocess
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    private_git = root / ".git"
    if not private_git.is_dir():
        print("Linked worktree: use git -c core.hooksPath=.githooks commit to run the hook.")
        return
    result = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"], cwd=root, text=True, capture_output=True
    )
    if result.returncode == 0 and result.stdout.strip():
        print("Keeping configured Git hooks. The project check is in .githooks/pre-commit.")
        return
    hooks = private_git / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "pre-commit"
    try:
        with hook.open("xb") as target:
            target.write((root / ".githooks/pre-commit").read_bytes())
    except FileExistsError:
        print("Keeping the existing pre-commit hook. The project check is in .githooks/pre-commit.")
        return
    hook.chmod(0o755)


if __name__ == "__main__":
    main()
