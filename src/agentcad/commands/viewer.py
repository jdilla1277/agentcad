"""Diagnostics and explicit opening for the local project viewer."""

import json

import click

from agentcad import project_viewer as live
from agentcad.project import get_project, project_options


def _active_viewer_metadata(layout, root):
    """Inspect the active project viewer record and manifest for accurate capabilities/context."""
    record = (
        live.read_json(live.project_record(live.project_token(root)), {})
        if (live.runtime_dir(create=False) / "config.json").is_file()
        else {}
    )
    active = record.get("active") or record.get("latest") or record.get("last_view") or {}
    version = active.get("version")
    label = active.get("label")
    revision_id = active.get("revision_id")
    has_b = active.get("kind") == "diff"
    has_parts = active.get("kind") == "parts_view"
    has_agent_view = active.get("kind") == "parts_view"
    has_review = bool(revision_id)

    if version is not None and layout.manifest_path.is_file():
        try:
            manifest = layout.read_manifest()
            entry = next(
                (v for v in reversed(manifest.get("versions", [])) if v.get("version") == version),
                None,
            )
            if entry is not None:
                vdir = layout.version_dir(entry)
                meta = live.read_json(vdir / "meta.json", {})
                vc = meta.get("viewer_context") or {}
                models = vc.get("models") or {}
                if "b" in models:
                    has_b = True
                if meta.get("parts"):
                    has_parts = True
                if any((vdir / name).is_file() for name in ("preview.png", "diff_side.png", "diff_overlay.png", "diff_volume.png")):
                    has_agent_view = True
                if not label:
                    label = meta.get("label") or entry.get("label")
        except Exception:
            pass

    return {
        "version": version,
        "label": label,
        "revision_id": revision_id,
        "has_b": has_b,
        "has_parts": has_parts,
        "has_agent_view": has_agent_view,
        "has_review": has_review,
    }


@click.command("viewer")
@click.argument(
    "action",
    type=click.Choice(["open", "status", "stop", "configure"]),
    default="open",
)
@click.option(
    "--revision",
    default=None,
    help="WIP: read status for this pinned revision; requires status and --experimental-changes.",
)
@click.option(
    "--mode",
    "viewer_mode",
    type=click.Choice(["single-a", "single-b", "side-by-side", "overlay", "agent-view", "parts", "spec"]),
    default=None,
    help="Configure viewer mode (open/configure).",
)
@click.option(
    "--camera",
    "camera_preset",
    type=click.Choice(["iso", "top", "bottom", "front", "back", "left", "right", "lower_iso"]),
    default=None,
    help="Configure camera preset (open/configure).",
)
@click.option("--isolate", "isolate_ids", multiple=True, help="Part id to isolate in the live viewer.")
@click.option("--hide", "hide_ids", multiple=True, help="Part id to hide in the live viewer.")
@click.option("--focus", "focus_id", default=None, help="Part id to focus the camera on.")
@click.option("--isolate-group", "isolate_group_ids", multiple=True, help="Group id to isolate in the live viewer.")
@click.option("--hide-group", "hide_group_ids", multiple=True, help="Group id to hide in the live viewer.")
@click.option("--focus-group", "focus_group_id", default=None, help="Group id to focus the camera on.")
@click.option("--ghost-rest/--no-ghost-rest", default=None, help="Make non-selected parts transparent.")
@click.option("--comments-open/--comments-closed", default=None, help="Open or close the comments panel.")
@click.option("--spec-open/--spec-closed", default=None, help="Open or close the spec/validation panel.")
@click.option(
    "--section",
    "section_spec",
    default=None,
    help="Interactive cutaway plane: X|Y|Z[=OFFSET_MM] (default midpoint), '-x=5' to flip, or 'off' to disable.",
)
@click.option("--section-flip/--no-section-flip", default=None, help="Flip the kept side of the interactive section plane.")
@click.option("--label", "handoff_label", default=None, help="Short handoff banner label.")
@click.option("--note", "handoff_note", default=None, help="Human-facing handoff note.")
@click.option("--entity-id", "entity_ids", multiple=True, help="Selected geometry entity ID to display in handoff context.")
@click.option("--config-json", default=None, help="Declarative ViewerConfig JSON object (open/configure).")
@click.option("--reset-config", is_flag=True, default=False, help="Clear the active agent ViewerConfig override.")
@click.option("--open/--no-open", "open_browser", default=True, help="Open or reuse the live browser tab (configure).")
@project_options
def viewer(
    action,
    revision,
    viewer_mode,
    camera_preset,
    isolate_ids,
    hide_ids,
    focus_id,
    isolate_group_ids,
    hide_group_ids,
    focus_group_id,
    ghost_rest,
    comments_open,
    spec_open,
    section_spec,
    section_flip,
    handoff_label,
    handoff_note,
    entity_ids,
    config_json,
    reset_config,
    open_browser,
):
    """Open, configure, inspect, or stop the local project viewer.

    The saved port and URLs survive stop/start. The next viewed build or
    `agentcad viewer open` restarts the service. Use `agentcad viewer configure`
    (or pass configuration options to `viewer open`) to steer the active live
    tab's mode, camera preset, part visibility, panels, or handoff note without
    spawning a separate viewer.
    """
    try:
        from agentcad.canonical_viewer import viewer_capabilities, viewer_handoff_context
        from agentcad.experimental_changes import enabled, required, guard_history
        from agentcad.viewer_config import build_viewer_config
        from agentcad.working_viewer import enable, prepare, state

        layout = get_project()
        root = layout.build_root
        viewer_config = build_viewer_config(
            config_json=config_json,
            mode=viewer_mode,
            camera_preset=camera_preset,
            isolate_ids=isolate_ids,
            hide_ids=hide_ids,
            focus_id=focus_id,
            isolate_group_ids=isolate_group_ids,
            hide_group_ids=hide_group_ids,
            focus_group_id=focus_group_id,
            ghost_rest=ghost_rest,
            comments_open=comments_open,
            spec_open=spec_open,
            section_spec=section_spec,
            section_flip=section_flip,
            label=handoff_label,
            note=handoff_note,
            entity_ids=entity_ids,
        )
        if reset_config and viewer_config is not None:
            raise ValueError("Cannot combine --reset-config with viewer configuration options.")
        if action in {"status", "stop"} and (viewer_config is not None or reset_config):
            raise ValueError(f"Viewer configuration options require 'viewer configure' or 'viewer open', not 'viewer {action}'.")
        if action == "configure" and viewer_config is None and not reset_config:
            raise ValueError("Provide at least one configuration option (such as --mode, --camera, --comments-open, --config-json) or --reset-config.")

        if revision is not None:
            required("Pinned viewer status requires explicit experimental opt-in.")
            if action != "status":
                from agentcad.project import ProjectError

                raise ProjectError(
                    "viewer_revision_status_only",
                    "--revision is a read-only status selector.",
                    "Use viewer status --revision REVISION, or view REVISION to open a pin.",
                )
        if action in {"open", "configure"}:
            guard_history(root)
            if (live.runtime_dir(create=False) / "config.json").is_file():
                record = live.read_json(
                    live.project_record(live.project_token(root)), {}
                )
                if record.get("experimental_changes"):
                    required(
                        "Opening an experimental working project requires explicit opt-in."
                    )
        experimental = enabled()
        click.get_current_context().meta["working_viewer_status"] = action == "status"
        if experimental:
            from agentcad.change_store import ChangeStore

            working_revision = ChangeStore(root).working_revision_id
            if action in {"open", "configure"} and working_revision:
                enable(root)
                try:
                    prepare(root, working_revision)
                except (OSError, ValueError, RuntimeError):
                    pass  # Open diagnostics even when geometry cannot render.
        if action == "status":
            result = (
                live.service_status()
                if (live.runtime_dir(create=False) / "config.json").is_file()
                else {"running": False, "port": None}
            )
            if (live.runtime_dir(create=False) / "config.json").is_file():
                record = live.read_json(
                    live.project_record(live.project_token(root)), {}
                )
                if record.get("viewer_config") is not None:
                    result["viewer_config"] = record["viewer_config"]
        elif action == "stop":
            result = live.stop_service()
        elif action == "configure":
            from agentcad.commands.view import _open_browser

            result = live.configure_project(
                root,
                viewer_config,
                _open_browser,
                launch_browser=open_browser,
                clear=reset_config,
            )
            active_meta = _active_viewer_metadata(layout, root)
            result["viewer_capabilities"] = viewer_capabilities(
                result,
                has_b=active_meta["has_b"],
                has_parts=active_meta["has_parts"],
                has_agent_view=active_meta["has_agent_view"],
                has_review=active_meta["has_review"],
            )
            result["context"] = viewer_handoff_context(
                layout,
                version=active_meta["version"],
                revision_id=active_meta["revision_id"],
                label=active_meta["label"],
                selected_ids=(viewer_config.get("handoff") or {}).get("selected_entity_ids") if viewer_config else None,
            )
        else:
            from agentcad.commands.view import _open_browser

            if viewer_config is not None or reset_config:
                result = live.configure_project(
                    root,
                    viewer_config,
                    _open_browser,
                    launch_browser=True,
                    clear=reset_config,
                )
            else:
                result = live.open_project(root, _open_browser)
            active_meta = _active_viewer_metadata(layout, root)
            result["viewer_capabilities"] = viewer_capabilities(
                result,
                has_b=active_meta["has_b"],
                has_parts=active_meta["has_parts"],
                has_agent_view=active_meta["has_agent_view"],
                has_review=active_meta["has_review"],
            )
            result["context"] = viewer_handoff_context(
                layout,
                version=active_meta["version"],
                revision_id=active_meta["revision_id"],
                label=active_meta["label"],
                selected_ids=(viewer_config.get("handoff") or {}).get("selected_entity_ids") if viewer_config else None,
            )
        if experimental and action != "stop":
            record = (
                live.read_json(live.project_record(live.project_token(root)), {})
                if (live.runtime_dir(create=False) / "config.json").is_file()
                else {}
            )
            result.update(state(root, record, revision))
        click.echo(json.dumps({"command": "viewer", "status": "success", **result}))
    except (live.ViewerUnavailable, OSError, ValueError) as exc:
        click.echo(
            json.dumps({"command": "viewer", "status": "error", "message": str(exc)})
        )
        raise SystemExit(1)
