"""Dynamic TemplatePack discovery, contract validation, and asset/driver resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from hzloom.template_scene_contract import TemplatePackError
from hzloom.visual_components import TEMPLATE_ID_PATTERN, TemplatePackManifest

_VALID_TEMPLATE_ID = re.compile(TEMPLATE_ID_PATTERN)


@dataclass(frozen=True)
class TemplatePackDiagnostic:
    """Validation failure recorded for a single broken TemplatePack directory."""

    template_id: str
    pack_dir: Path
    message: str


@dataclass(frozen=True)
class TemplateDiscoveryResult:
    """Combined valid TemplatePacks and isolated validation diagnostics."""

    packs: list[TemplatePack]
    errors: list[TemplatePackDiagnostic]


@dataclass(frozen=True)
class TemplatePack:
    """Validated, ready-to-assemble Blender TemplatePack descriptor."""

    manifest: TemplatePackManifest
    root_dir: Path
    entry_blend_path: Path
    build_script_path: Path | None
    render_script_path: Path
    resolved_fonts: dict[str, Path]
    resolved_vectors: dict[str, Path]
    preview_thumbnail_path: Path | None


def get_default_templates_root() -> Path:
    """Locate the repository `templates/` directory."""
    repo_root = Path(__file__).resolve().parents[2]
    templates_dir = repo_root / "templates"
    if templates_dir.is_dir():
        return templates_dir
    cwd_templates = Path.cwd() / "templates"
    if cwd_templates.is_dir():
        return cwd_templates
    raise FileNotFoundError("Could not locate HzLoom templates/ directory")


def get_universal_blender_driver() -> Path:
    """Return path to the standardized universal Blender 5.x scene driver."""
    return Path(__file__).resolve().with_name("blender_driver.py")


def _resolve_pack_subpath(pack_root: Path, rel_path: str, label: str) -> Path:
    raw = Path(rel_path)
    if raw.is_absolute():
        raise TemplatePackError(f"{label} must be a relative path inside template pack: {rel_path}")
    resolved_root = pack_root.resolve()
    candidate = (resolved_root / raw).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise TemplatePackError(
            f"{label} escapes template pack root (must stay inside template pack): {rel_path}"
        )
    return candidate


def _resolve_entry_paths(root: Path, manifest: TemplatePackManifest) -> tuple[Path, Path | None]:
    entry_blend_path = _resolve_pack_subpath(root, manifest.entry_blend, "entry_blend")
    build_script_path: Path | None = None
    if manifest.build_script:
        build_script_path = _resolve_pack_subpath(root, manifest.build_script, "build_script")
        if build_script_path.exists() and not build_script_path.is_file():
            raise TemplatePackError(
                f"TemplatePack {manifest.template_id!r} build_script must be a file: "
                f"{manifest.build_script!r}"
            )
    entry_is_file = entry_blend_path.is_file()
    if entry_blend_path.exists() and not entry_is_file:
        raise TemplatePackError(
            f"TemplatePack {manifest.template_id!r} entry_blend must be a file, "
            f"got non-file path: {manifest.entry_blend!r}"
        )
    has_build = build_script_path is not None and build_script_path.is_file()
    if not entry_is_file and not has_build:
        raise TemplatePackError(
            f"TemplatePack {manifest.template_id!r} must provide an existing entry_blend "
            f"({manifest.entry_blend!r}) or build_script ({manifest.build_script!r})"
        )
    return entry_blend_path, build_script_path


def validate_template_pack(pack_dir: str | Path) -> TemplatePack:
    """Validate a TemplatePack directory against the HzLoom 2.0 template specification."""
    root = Path(pack_dir).resolve()
    if not root.is_dir():
        raise TemplatePackError(f"TemplatePack directory does not exist: {root}")

    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise TemplatePackError(f"TemplatePack missing manifest.json: {manifest_path}")

    try:
        manifest = TemplatePackManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError, ValueError) as exc:
        raise TemplatePackError(f"Invalid manifest.json in {root}: {exc}") from exc

    if manifest.template_id != root.name:
        raise TemplatePackError(
            f"TemplatePack folder name {root.name!r} does not match manifest "
            f"template_id {manifest.template_id!r}"
        )
    entry_blend_path, build_script_path = _resolve_entry_paths(root, manifest)

    if manifest.render_script:
        render_script_path = _resolve_pack_subpath(root, manifest.render_script, "render_script")
        if not render_script_path.is_file():
            raise TemplatePackError(
                f"Declared render_script does not exist in {manifest.template_id!r}: "
                f"{manifest.render_script}"
            )
    else:
        render_script_path = get_universal_blender_driver()

    resolved_fonts: dict[str, Path] = {}
    for font_key, rel_font in manifest.assets.fonts.items():
        font_path = _resolve_pack_subpath(root, rel_font, f"assets.fonts[{font_key!r}]")
        if not font_path.is_file():
            raise TemplatePackError(
                f"Declared font asset {font_key!r} missing in {manifest.template_id!r}: {rel_font}"
            )
        resolved_fonts[font_key] = font_path

    resolved_vectors: dict[str, Path] = {}
    for vec_key, rel_vec in manifest.assets.vectors.items():
        vec_path = _resolve_pack_subpath(root, rel_vec, f"assets.vectors[{vec_key!r}]")
        if not vec_path.is_file():
            raise TemplatePackError(
                f"Declared vector asset {vec_key!r} missing in {manifest.template_id!r}: {rel_vec}"
            )
        resolved_vectors[vec_key] = vec_path

    preview_thumb_path: Path | None = None
    if manifest.assets.preview_thumbnail:
        preview_thumb_path = _resolve_pack_subpath(
            root, manifest.assets.preview_thumbnail, "assets.preview_thumbnail"
        )
        if not preview_thumb_path.is_file():
            raise TemplatePackError(
                f"Declared preview_thumbnail missing in {manifest.template_id!r}: "
                f"{manifest.assets.preview_thumbnail}"
            )

    return TemplatePack(
        manifest=manifest,
        root_dir=root,
        entry_blend_path=entry_blend_path,
        build_script_path=build_script_path,
        render_script_path=render_script_path,
        resolved_fonts=resolved_fonts,
        resolved_vectors=resolved_vectors,
        preview_thumbnail_path=preview_thumb_path,
    )


def discover_templates_with_errors(
    templates_root: str | Path | None = None,
) -> TemplateDiscoveryResult:
    """Discover all valid TemplatePacks while capturing per-pack errors without failing others."""
    root = Path(templates_root) if templates_root is not None else get_default_templates_root()
    if not root.is_dir():
        raise FileNotFoundError(f"Templates root directory does not exist: {root}")

    packs: list[TemplatePack] = []
    errors: list[TemplatePackDiagnostic] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name.startswith(".") or child.name == "__pycache__":
            continue
        if not (child / "manifest.json").is_file():
            errors.append(
                TemplatePackDiagnostic(
                    template_id=child.name,
                    pack_dir=child.resolve(),
                    message=f"TemplatePack folder missing manifest.json: {child / 'manifest.json'}",
                )
            )
            continue
        try:
            packs.append(validate_template_pack(child))
        except (TemplatePackError, OSError) as exc:
            errors.append(
                TemplatePackDiagnostic(
                    template_id=child.name,
                    pack_dir=child.resolve(),
                    message=str(exc),
                )
            )
    return TemplateDiscoveryResult(packs=packs, errors=errors)


def discover_templates(
    templates_root: str | Path | None = None,
    *,
    strict: bool = True,
) -> list[TemplatePack]:
    """Discover and validate all TemplatePacks under `templates_root` without code changes."""
    result = discover_templates_with_errors(templates_root=templates_root)
    if strict and result.errors:
        raise TemplatePackError(result.errors[0].message)
    return result.packs


def load_template_pack(
    template_id: str,
    *,
    templates_root: str | Path | None = None,
) -> TemplatePack:
    """Load and validate a single TemplatePack by `template_id`."""
    if not _VALID_TEMPLATE_ID.fullmatch(template_id):
        raise TemplatePackError(f"Invalid template_id: {template_id!r}")
    root = Path(templates_root) if templates_root is not None else get_default_templates_root()
    pack_dir = root / template_id
    if not pack_dir.is_dir():
        raise FileNotFoundError(f"TemplatePack not found: {template_id!r} under {root}")
    return validate_template_pack(pack_dir)
