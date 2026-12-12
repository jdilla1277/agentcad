"""Declarative ViewerConfig schema, validation, and option normalization.

No CAD imports: safe to import from ``project_viewer``, ``viewer_service``,
CLI commands, and MCP tools without loading OCCT.
"""
from __future__ import annotations

import json
import math
import re
import secrets
from typing import Any

SCHEMA_VERSION = 1

VALID_MODES = frozenset({
    "single-a",
    "single-b",
    "side-by-side",
    "overlay",
    "agent-view",
    "parts",
    "spec",
})

VALID_CAMERA_PRESETS = frozenset({
    "iso",
    "top",
    "bottom",
    "front",
    "back",
    "left",
    "right",
    "lower_iso",
})

VALID_SECTION_AXES = frozenset({"x", "y", "z"})

_NONCE_RE = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "config_nonce",
    "mode",
    "camera",
    "parts",
    "section",
    "panels",
    "handoff",
})


def make_config_nonce() -> str:
    """Return a unique nonce identifying an explicit agent viewer config update."""
    return f"cfg_{secrets.token_hex(8)}"


def _require_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _require_vec3(value: Any, field: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{field} must be a 3-element [x, y, z] array")
    result: list[float] = []
    for item in value:
        if type(item) is bool or not isinstance(item, (int, float)):
            raise ValueError(f"{field} values must be finite numbers")
        num = float(item)
        if not math.isfinite(num):
            raise ValueError(f"{field} values must be finite numbers")
        result.append(num)
    return result


def _require_str_list(
    value: Any,
    field: str,
    *,
    max_items: int = 200,
    max_len: int = 160,
) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be an array of strings")
    if len(value) > max_items:
        raise ValueError(f"{field} exceeds maximum length of {max_items}")
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field} items must be non-empty strings")
        trimmed = item.strip()
        if len(trimmed) > max_len:
            raise ValueError(f"{field} item exceeds {max_len} characters")
        if trimmed not in seen:
            seen.add(trimmed)
            result.append(trimmed)
    return result


def _optional_str(value: Any, field: str, *, max_len: int = 200) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_len:
        raise ValueError(f"{field} exceeds {max_len} characters")
    return trimmed


def normalize_viewer_config(
    raw: dict[str, Any],
    *,
    generate_nonce: bool = True,
) -> dict[str, Any]:
    """Validate and normalize a declarative ViewerConfig object."""
    if not isinstance(raw, dict):
        raise ValueError("viewer_config must be a JSON object")

    unknown = sorted(set(raw.keys()) - _TOP_LEVEL_KEYS)
    if unknown:
        raise ValueError(
            f"Unknown viewer_config keys: {', '.join(unknown)}. "
            f"Allowed keys: {', '.join(sorted(_TOP_LEVEL_KEYS))}"
        )

    schema_version = raw.get("schema_version", SCHEMA_VERSION)
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise ValueError(f"Unsupported viewer_config schema_version: {schema_version!r}")

    nonce = raw.get("config_nonce")
    if nonce is not None:
        if not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce):
            raise ValueError("config_nonce must match [a-zA-Z0-9_-]{1,80}")
    elif generate_nonce:
        nonce = make_config_nonce()

    result: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if nonce is not None:
        result["config_nonce"] = nonce

    if "mode" in raw and raw["mode"] is not None:
        mode = raw["mode"]
        if not isinstance(mode, str) or mode not in VALID_MODES:
            raise ValueError(
                f"Invalid mode {mode!r}; expected one of: {', '.join(sorted(VALID_MODES))}"
            )
        result["mode"] = mode

    if "camera" in raw and raw["camera"] is not None:
        cam = raw["camera"]
        if not isinstance(cam, dict):
            raise ValueError("camera must be an object")
        cam_allowed = {"preset", "position", "target"}
        cam_unknown = sorted(set(cam.keys()) - cam_allowed)
        if cam_unknown:
            raise ValueError(
                f"Unknown camera keys: {', '.join(cam_unknown)}. "
                f"Allowed keys: {', '.join(sorted(cam_allowed))}"
            )
        norm_cam: dict[str, Any] = {}
        preset = cam.get("preset")
        has_pos = cam.get("position") is not None
        has_target = cam.get("target") is not None
        if preset is not None and (has_pos or has_target):
            raise ValueError("Specify camera.preset OR camera.position/target, not both")
        if preset is not None:
            if not isinstance(preset, str) or preset not in VALID_CAMERA_PRESETS:
                raise ValueError(
                    f"Invalid camera.preset {preset!r}; expected one of: "
                    f"{', '.join(sorted(VALID_CAMERA_PRESETS))}"
                )
            norm_cam["preset"] = preset
        elif has_pos or has_target:
            if not (has_pos and has_target):
                raise ValueError("camera.position and camera.target must be provided together")
            norm_cam["position"] = _require_vec3(cam["position"], "camera.position")
            norm_cam["target"] = _require_vec3(cam["target"], "camera.target")
        if norm_cam:
            result["camera"] = norm_cam

    if "parts" in raw and raw["parts"] is not None:
        parts = raw["parts"]
        if not isinstance(parts, dict):
            raise ValueError("parts must be an object")
        parts_allowed = {
            "selected",
            "focus",
            "isolated",
            "hidden",
            "focus_group",
            "isolated_groups",
            "hidden_groups",
            "ghost_rest",
        }
        parts_unknown = sorted(set(parts.keys()) - parts_allowed)
        if parts_unknown:
            raise ValueError(
                f"Unknown parts keys: {', '.join(parts_unknown)}. "
                f"Allowed keys: {', '.join(sorted(parts_allowed))}"
            )
        norm_parts: dict[str, Any] = {}
        if "selected" in parts:
            norm_parts["selected"] = _optional_str(parts["selected"], "parts.selected")
        if "focus" in parts:
            norm_parts["focus"] = _optional_str(parts["focus"], "parts.focus")
        if "focus_group" in parts:
            norm_parts["focus_group"] = _optional_str(parts["focus_group"], "parts.focus_group")
        if "isolated" in parts and parts["isolated"] is not None:
            norm_parts["isolated"] = _require_str_list(parts["isolated"], "parts.isolated")
        if "hidden" in parts and parts["hidden"] is not None:
            norm_parts["hidden"] = _require_str_list(parts["hidden"], "parts.hidden")
        if "isolated_groups" in parts and parts["isolated_groups"] is not None:
            norm_parts["isolated_groups"] = _require_str_list(
                parts["isolated_groups"], "parts.isolated_groups"
            )
        if "hidden_groups" in parts and parts["hidden_groups"] is not None:
            norm_parts["hidden_groups"] = _require_str_list(
                parts["hidden_groups"], "parts.hidden_groups"
            )
        if "ghost_rest" in parts and parts["ghost_rest"] is not None:
            norm_parts["ghost_rest"] = _require_bool(parts["ghost_rest"], "parts.ghost_rest")
        if norm_parts:
            result["parts"] = norm_parts

    if "section" in raw and raw["section"] is not None:
        sec = raw["section"]
        if not isinstance(sec, dict):
            raise ValueError("section must be an object")
        sec_allowed = {"enabled", "axis", "offset_mm", "flip"}
        sec_unknown = sorted(set(sec.keys()) - sec_allowed)
        if sec_unknown:
            raise ValueError(
                f"Unknown section keys: {', '.join(sec_unknown)}. "
                f"Allowed keys: {', '.join(sorted(sec_allowed))}"
            )
        norm_sec: dict[str, Any] = {}
        if "enabled" in sec and sec["enabled"] is not None:
            norm_sec["enabled"] = _require_bool(sec["enabled"], "section.enabled")
        if "axis" in sec and sec["axis"] is not None:
            axis = sec["axis"]
            if not isinstance(axis, str) or axis.lower() not in VALID_SECTION_AXES:
                raise ValueError("section.axis must be 'x', 'y', or 'z'")
            norm_sec["axis"] = axis.lower()
        if "offset_mm" in sec and sec["offset_mm"] is not None:
            offset = sec["offset_mm"]
            if type(offset) is bool or not isinstance(offset, (int, float)) or not math.isfinite(float(offset)):
                raise ValueError("section.offset_mm must be a finite number")
            norm_sec["offset_mm"] = float(offset)
        if "flip" in sec and sec["flip"] is not None:
            norm_sec["flip"] = _require_bool(sec["flip"], "section.flip")
        if norm_sec:
            norm_sec.setdefault("enabled", True)
            result["section"] = norm_sec

    if "panels" in raw and raw["panels"] is not None:
        panels = raw["panels"]
        if not isinstance(panels, dict):
            raise ValueError("panels must be an object")
        panels_allowed = {"spec_open", "comments_open"}
        panels_unknown = sorted(set(panels.keys()) - panels_allowed)
        if panels_unknown:
            raise ValueError(
                f"Unknown panels keys: {', '.join(panels_unknown)}. "
                f"Allowed keys: {', '.join(sorted(panels_allowed))}"
            )
        norm_panels: dict[str, Any] = {}
        if "spec_open" in panels and panels["spec_open"] is not None:
            norm_panels["spec_open"] = _require_bool(panels["spec_open"], "panels.spec_open")
        if "comments_open" in panels and panels["comments_open"] is not None:
            norm_panels["comments_open"] = _require_bool(
                panels["comments_open"], "panels.comments_open"
            )
        if norm_panels:
            result["panels"] = norm_panels

    if "handoff" in raw and raw["handoff"] is not None:
        handoff = raw["handoff"]
        if not isinstance(handoff, dict):
            raise ValueError("handoff must be an object")
        handoff_allowed = {"label", "note", "selected_entity_ids"}
        handoff_unknown = sorted(set(handoff.keys()) - handoff_allowed)
        if handoff_unknown:
            raise ValueError(
                f"Unknown handoff keys: {', '.join(handoff_unknown)}. "
                f"Allowed keys: {', '.join(sorted(handoff_allowed))}"
            )
        norm_handoff: dict[str, Any] = {}
        label = _optional_str(handoff.get("label"), "handoff.label", max_len=200)
        if label is not None:
            norm_handoff["label"] = label
        note = _optional_str(handoff.get("note"), "handoff.note", max_len=1000)
        if note is not None:
            norm_handoff["note"] = note
        if "selected_entity_ids" in handoff and handoff["selected_entity_ids"] is not None:
            norm_handoff["selected_entity_ids"] = _require_str_list(
                handoff["selected_entity_ids"],
                "handoff.selected_entity_ids",
                max_items=100,
                max_len=160,
            )
        if norm_handoff:
            result["handoff"] = norm_handoff

    return result


_SECTION_SPEC_RE = re.compile(
    r"^\s*(?P<sign>[+-])?\s*(?P<axis>[xyzXYZ])(?:\s*=\s*(?P<offset>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?))?\s*$"
)


def parse_section_spec(spec: str, *, flip: bool | None = None) -> dict[str, Any]:
    """Parse a section spec like 'x', 'x=0', '-y=12.5', 'z=-3', or 'off'.

    Pure-Python (no CAD imports). Returns a ViewerConfig-compatible section dict:
      {'enabled': True, 'axis': 'x'|'y'|'z', 'flip': bool, ['offset_mm': float]}
    or {'enabled': False} for 'off'/'none'.
    """
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("Section spec must be non-empty (e.g. 'x', 'y=0', 'z=12.5', '-x=5', or 'off').")
    cleaned = spec.strip()
    if cleaned.lower() in {"off", "none", "false", "disable", "disabled"}:
        if flip:
            raise ValueError("Cannot combine --section off with --section-flip.")
        return {"enabled": False}
    match = _SECTION_SPEC_RE.fullmatch(cleaned)
    if not match:
        raise ValueError(
            f"Invalid section spec '{spec}'. Expected AXIS[=OFFSET_MM] such as 'x', 'y=0', 'z=10.5', '-x=5', or 'off'."
        )
    axis = match.group("axis").lower()
    sign_flip = match.group("sign") == "-"
    resolved_flip = bool(sign_flip if flip is None else (sign_flip ^ bool(flip)))
    result: dict[str, Any] = {
        "enabled": True,
        "axis": axis,
        "flip": resolved_flip,
    }
    offset_str = match.group("offset")
    if offset_str is not None:
        offset_val = float(offset_str)
        if not math.isfinite(offset_val):
            raise ValueError(f"Invalid section offset in '{spec}'. Expected a finite number in mm.")
        result["offset_mm"] = offset_val
    return result


def parse_viewer_config_json(raw_json: str) -> dict[str, Any]:
    """Parse a CLI ``--config-json`` string into a raw dict."""
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid --config-json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("--config-json must decode to a JSON object")
    return parsed


def build_viewer_config(
    *,
    config_json: str | None = None,
    base_config: dict[str, Any] | None = None,
    mode: str | None = None,
    camera_preset: str | None = None,
    isolate_ids: tuple[str, ...] | list[str] = (),
    hide_ids: tuple[str, ...] | list[str] = (),
    focus_id: str | None = None,
    isolate_group_ids: tuple[str, ...] | list[str] = (),
    hide_group_ids: tuple[str, ...] | list[str] = (),
    focus_group_id: str | None = None,
    ghost_rest: bool | None = None,
    comments_open: bool | None = None,
    spec_open: bool | None = None,
    section_spec: str | None = None,
    section_flip: bool | None = None,
    label: str | None = None,
    note: str | None = None,
    entity_ids: tuple[str, ...] | list[str] = (),
    generate_nonce: bool = True,
) -> dict[str, Any] | None:
    """Combine optional JSON config and explicit CLI flags into a normalized ViewerConfig.

    Returns ``None`` when no configuration fields were supplied.
    """
    merged: dict[str, Any] = {}
    if base_config is not None:
        merged = json.loads(json.dumps(base_config))
    if config_json is not None:
        parsed = parse_viewer_config_json(config_json)
        for key, value in parsed.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value

    if mode is not None:
        merged["mode"] = mode

    if camera_preset is not None:
        merged["camera"] = {"preset": camera_preset}

    parts: dict[str, Any] = dict(merged.get("parts") or {})
    if isolate_ids:
        parts["isolated"] = list(isolate_ids)
    if hide_ids:
        parts["hidden"] = list(hide_ids)
    if focus_id is not None:
        parts["focus"] = focus_id
    if isolate_group_ids:
        parts["isolated_groups"] = list(isolate_group_ids)
    if hide_group_ids:
        parts["hidden_groups"] = list(hide_group_ids)
    if focus_group_id is not None:
        parts["focus_group"] = focus_group_id
    if ghost_rest is not None:
        parts["ghost_rest"] = ghost_rest
    if parts:
        merged["parts"] = parts

    panels: dict[str, Any] = dict(merged.get("panels") or {})
    if comments_open is not None:
        panels["comments_open"] = comments_open
    if spec_open is not None:
        panels["spec_open"] = spec_open
    if panels:
        merged["panels"] = panels

    if section_spec is not None:
        parsed_section = parse_section_spec(section_spec, flip=section_flip)
        merged["section"] = {"enabled": False} if parsed_section.get("enabled") is False else parsed_section
    elif section_flip is not None:
        existing_sec = merged.get("section")
        if not isinstance(existing_sec, dict) or not existing_sec:
            raise ValueError("--section-flip / --no-section-flip requires --section or a config section.")
        if existing_sec.get("enabled") is False:
            raise ValueError("Cannot combine --section-flip / --no-section-flip with a disabled section.")
        sec = dict(existing_sec)
        sec["flip"] = bool(section_flip)
        merged["section"] = sec

    handoff: dict[str, Any] = dict(merged.get("handoff") or {})
    if label is not None:
        handoff["label"] = label
    if note is not None:
        handoff["note"] = note
    if entity_ids:
        handoff["selected_entity_ids"] = list(entity_ids)
    if handoff:
        merged["handoff"] = handoff

    if not merged:
        return None
    return normalize_viewer_config(merged, generate_nonce=generate_nonce)
