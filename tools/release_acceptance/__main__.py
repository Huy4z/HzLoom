"""Allow `python -m tools.release_acceptance` invocation of the release CLI."""

from __future__ import annotations

from tools.release_acceptance.cli import main

raise SystemExit(main())
