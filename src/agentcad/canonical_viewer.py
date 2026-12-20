"""Canonical viewer context, auto-initialization, and capability helpers.

Every normal 3D preview entry point (run, import, view, diff --visual,
parts view, and retained revisions) shares this builder so viewer HTMLs
carry consistent identity, parts, comparison context, and live HTTP
handoff metadata instead of producing ad-hoc partial viewers.
"""

from __future__ import annotations

import json
from pathlib import Path

from agentcad import project_viewer as live
from agentcad.project import ProjectLayout, get_project


def validate_project_for_view() -> ProjectLayout:
    """Validate an existing or configured build root before writing any files.

    Raises ``ProjectError`` for uninitialized ``--build-dir`` / configured
    overrides or corrupt/foreign manifests without creating directories.
    """
    layout = get_project()
    if layout.manifest_path.exists():
        layout.read_manifest()
        return layout
    if layout.configured:
        raise layout.missing_manifest()
    return layout


def ensure_project_for_view() -> tuple[ProjectLayout, bool]:
    """Return the active project layout, bootstrapping a manifest if absent.

    Reuses an existing project after validating its manifest. Respects
    explicit ``--build-dir`` / configured ``agentcad.toml`` overrides by
    raising ``missing_manifest()`` (with ``use_existing_project`` recovery)
    rather than silently creating a rogue project and splitting comments.
    Auto-bootstraps only when no project or configured build dir exists yet.
    """
    layout = validate_project_for_view()
    if layout.manifest_path.exists():
        return layout, False
    layout.preflight()
    from agentcad.commands.init import _bootstrap_manifest

    _bootstrap_manifest()
    return layout, True


def _existing_file(path: Path) -> Path | None:
    return path if path.is_file() else None


def resolve_recorded_version_assets(
    layout: ProjectLayout,
    file_path: str | Path,
) -> dict | None:
    """If ``file_path`` belongs to a recorded project version, return its assets."""
    if not layout.manifest_path.is_file():
        return None
    try:
        target = Path(file_path).resolve()
        manifest = layout.read_manifest()
    except Exception:
        return None
    for entry in reversed(manifest.get("versions", [])):
        try:
            version_dir = layout.version_dir(entry)
        except Exception:
            continue
        if not target.is_relative_to(version_dir):
            continue
        meta_path = version_dir / "meta.json"
        meta = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text())
            except (OSError, ValueError):
                meta = {}
        parts = meta.get("parts") or []
        groups = meta.get("groups") or []
        version = meta.get("version", entry.get("version"))
        label = meta.get("label", entry.get("label"))
        return {
            "version": version,
            "label": label,
            "version_dir": version_dir,
            "glb": _existing_file(version_dir / "output.glb"),
            "parts": parts,
            "groups": groups,
            "preview_png": _existing_file(version_dir / "preview.png"),
            "diff_side_png": _existing_file(version_dir / "diff_side.png"),
            "diff_overlay_png": _existing_file(version_dir / "diff_overlay.png"),
            "diff_volume_png": _existing_file(version_dir / "diff_volume.png"),
        }
    return None


def build_viewer_context(
    *,
    root: Path | None = None,
    label: str | None = None,
    kind: str = "view",
    version: int | str | None = None,
    revision_id: str | None = None,
    receipt_sha256: str | None = None,
    view_id: str | None = None,
    source: str | None = None,
    models: dict | None = None,
    live_url: str | None = None,
    ensure_live_url: bool = False,
) -> dict:
    """Build a uniform ``VIEWER_CONTEXT`` payload embedded in viewer HTML."""
    resolved_live_url = live_url
    if resolved_live_url is None and root is not None:
        if ensure_live_url:
            try:
                live.ensure_service()
            except Exception:
                pass
        resolved_live_url = live.live_project_url(
            Path(root),
            view_id=view_id,
            revision_id=revision_id,
            version=version if kind == "version" else None,
        )
    context: dict = {"kind": kind}
    if version is not None:
        context["version"] = version
    if revision_id is not None:
        context["revision_id"] = revision_id
    if receipt_sha256 is not None:
        context["receipt_sha256"] = receipt_sha256
    if label is not None:
        context["label"] = label
    if source is not None:
        context["source"] = source
    if root is not None:
        context["project_root"] = str(Path(root).resolve())
    if resolved_live_url is not None:
        context["live_url"] = resolved_live_url
    if models is not None:
        context["models"] = models
    else:
        model_a = {}
        if version is not None:
            model_a["version"] = version
        if revision_id is not None:
            model_a["revision_id"] = revision_id
        if receipt_sha256 is not None:
            model_a["receipt_sha256"] = receipt_sha256
        if label is not None:
            model_a["label"] = label
        if source is not None:
            model_a["source"] = source
        context["models"] = {"a": model_a}
    return context


def viewer_capabilities(
    project_viewer: dict | None,
    *,
    has_b: bool = False,
    has_parts: bool = False,
    has_agent_view: bool = False,
    has_review: bool = False,
) -> dict:
    """Return structured viewer capabilities so agents never guess or generalize."""
    live_ok = bool(
        project_viewer
        and project_viewer.get("url")
        and project_viewer.get("status") != "unavailable"
    )
    modes = ["single-a"]
    if has_b:
        modes.extend(["single-b", "side-by-side", "overlay"])
    if has_agent_view:
        modes.append("agent-view")
    if has_parts:
        modes.append("parts")
    if has_review:
        modes.append("spec")
    return {
        "canonical": live_ok,
        "live_updates": live_ok,
        "configurable": live_ok,
        "comments_enabled": bool(
            live_ok and project_viewer.get("comments_enabled", True)
        ),
        "available_modes": modes,
    }


def viewer_handoff_context(
    layout: ProjectLayout,
    *,
    version: int | str | None = None,
    revision_id: str | None = None,
    label: str | None = None,
    source: str | None = None,
    selected_ids: list[str] | None = None,
) -> dict:
    """Return explicit project/model/selection provenance for viewer handoffs."""
    payload = {
        "project_root": str(layout.project_root),
        "build_root": str(layout.build_root),
    }
    if version is not None:
        payload["version"] = version
    if revision_id is not None:
        payload["revision_id"] = revision_id
    if label is not None:
        payload["label"] = label
    if source is not None:
        payload["source"] = source
    if selected_ids:
        payload["selected_ids"] = list(selected_ids)
    return payload
