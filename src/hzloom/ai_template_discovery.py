"""Non-strict TemplatePack discovery shared by AI propose/apply/undo workflows."""

from __future__ import annotations

import logging
from pathlib import Path

from hzloom.template_registry import TemplatePack, discover_templates_with_errors

_LOGGER = logging.getLogger(__name__)


def discover_ai_template_packs(templates_root: str | Path | None) -> dict[str, TemplatePack]:
    """Return valid AI TemplatePacks keyed by template_id while isolating broken packs."""
    discovery = discover_templates_with_errors(templates_root)
    for diagnostic in discovery.errors:
        _LOGGER.warning(
            "Skipping invalid TemplatePack %s during AI workflow: %s",
            diagnostic.template_id,
            diagnostic.message,
        )
    if not discovery.packs:
        raise RuntimeError("No valid TemplatePacks found")
    return {pack.manifest.template_id: pack for pack in discovery.packs}


def discover_ai_template_ids(templates_root: str | Path | None) -> set[str]:
    """Return the set of valid AI template ids, ignoring broken unrelated packs."""
    return set(discover_ai_template_packs(templates_root).keys())
