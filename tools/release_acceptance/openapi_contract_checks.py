"""Structural compatibility checks against the frozen legacy OpenAPI snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import expect_json
from tools.release_acceptance.release_inputs import sha256_file
from tools.release_acceptance.workspace import ReleaseWorkspace

_ANNOTATION_KEYS = frozenset({"title", "description", "summary", "examples", "example"})


def _assert_property_map(old: Any, new: Any, where: str, *, request: bool) -> None:
    if not isinstance(old, dict) or not isinstance(new, dict):
        if old != new:
            raise ReleaseAcceptanceError(
                f"OpenAPI contract drift at {where}: properties mapping changed"
            )
        return
    for name, schema in old.items():
        if name not in new:
            raise ReleaseAcceptanceError(f"OpenAPI missing key {name} at {where}")
        _assert_contract(schema, new[name], f"{where}/{name}", request=request)


def _assert_contract(
    old: Any,
    new: Any,
    where: str,
    *,
    request: bool,
    property_map: bool = False,
) -> None:
    if property_map:
        _assert_property_map(old, new, where, request=request)
        return
    if not isinstance(old, dict):
        if new != old:
            raise ReleaseAcceptanceError(f"OpenAPI contract drift at {where}: {old!r} != {new!r}")
        return
    if not isinstance(new, dict):
        raise ReleaseAcceptanceError(f"OpenAPI contract drift at {where}: expected object")
    for key, value in old.items():
        if key in _ANNOTATION_KEYS:
            continue
        if key == "required" and isinstance(value, list):
            current = set(new.get(key, []))
            expected = set(value)
            valid = current <= expected if request else expected <= current
            if not valid:
                raise ReleaseAcceptanceError(f"OpenAPI required fields drifted at {where}")
            continue
        if key not in new:
            raise ReleaseAcceptanceError(f"OpenAPI missing key {key} at {where}")
        if key == "properties":
            _assert_contract(
                value,
                new[key],
                f"{where}/{key}",
                request=request,
                property_map=True,
            )
            continue
        _assert_contract(value, new[key], f"{where}/{key}", request=request)
    if request and "required" not in old and new.get("required"):
        raise ReleaseAcceptanceError(f"OpenAPI request field became required at {where}")


def _assert_operation(old: dict[str, Any], new: dict[str, Any], label: str) -> None:
    expected = {(p["name"], p["in"]): p for p in old.get("parameters", [])}
    actual = {(p["name"], p["in"]): p for p in new.get("parameters", [])}
    for key, parameter in expected.items():
        if key not in actual:
            raise ReleaseAcceptanceError(f"OpenAPI missing parameter {key} in {label}")
        _assert_contract(parameter, actual[key], f"{label}/{key}", request=True)
    extra_required = [key for key, p in actual.items() if key not in expected and p.get("required")]
    if extra_required:
        raise ReleaseAcceptanceError(f"OpenAPI added required params in {label}: {extra_required}")
    if "requestBody" in old:
        _assert_contract(old["requestBody"], new["requestBody"], label, request=True)
    elif new.get("requestBody", {}).get("required"):
        raise ReleaseAcceptanceError(f"OpenAPI made requestBody required in {label}")
    _assert_contract(old["responses"], new["responses"], label, request=False)


def compare_frozen_openapi(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Fail closed when old endpoints/schemas are missing or structurally incompatible."""
    new_paths = new.get("paths")
    if not isinstance(new_paths, dict):
        raise ReleaseAcceptanceError("OpenAPI response missing paths object")
    operation_count = 0
    for path, methods in old.get("paths", {}).items():
        for method, operation in methods.items():
            if path not in new_paths or method not in new_paths[path]:
                raise ReleaseAcceptanceError(f"Frozen endpoint missing: {method.upper()} {path}")
            _assert_operation(operation, new_paths[path][method], f"{method.upper()} {path}")
            operation_count += 1
    old_schemas = (old.get("components") or {}).get("schemas") or {}
    actual_schemas = (new.get("components") or {}).get("schemas") or {}
    if not isinstance(actual_schemas, dict):
        raise ReleaseAcceptanceError("OpenAPI response missing component schemas")
    for key, schema in old_schemas.items():
        if key not in actual_schemas:
            raise ReleaseAcceptanceError(f"Frozen OpenAPI schema missing: {key}")
        is_request = key.startswith(("Body_", "Update", "Create")) or key.endswith("Request")
        _assert_contract(schema, actual_schemas[key], key, request=is_request)
    return {
        "frozen_operations": operation_count,
        "frozen_schemas": len(old_schemas),
    }


def check_frozen_openapi_contract(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Compare live OpenAPI operations and schemas against the frozen 329f6f3 contract."""
    fixture = Path(str(ws.extra["reference_media_dir"])) / "old-http-openapi.json"
    old = json.loads(fixture.read_text(encoding="utf-8"))
    new = expect_json(ws.http("GET", "/openapi.json"), 200, "GET /openapi.json")
    metrics = compare_frozen_openapi(old, new)
    metrics["fixture_sha256"] = sha256_file(fixture)
    return {"metrics": metrics, "artifacts": [fixture.as_posix()]}
