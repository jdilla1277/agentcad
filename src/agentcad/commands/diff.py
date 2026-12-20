import json
import shlex
import sys
from pathlib import Path

import click
from agentcad.project import get_project, project_options, derived_dir

from agentcad.commands._daemon_routing import (
    maybe_route_through_daemon,
    maybe_spawn_daemon_for_next_run,
)
from agentcad.comparison_phases import ComparisonPhaseRecorder
from agentcad.manifest import load_manifest
from agentcad.step_io import load_cad_shape

_CAD_FILE_SUFFIXES = {".step", ".stp", ".brep"}


def _add_exact_recovery_suggestion(data, ref1, ref2):
    """Make explicit-diff recovery advice directly runnable."""
    comparison = data
    data = comparison.get("exact_attempt", comparison)
    command = "agentcad diff {} {}".format(
        shlex.quote(str(ref1)),
        shlex.quote(str(ref2)),
    )
    status = data.get("status")
    if status == "timeout":
        timeout_s = data.get("timeout_s")
        next_timeout = max(60.0, float(timeout_s or 0) * 2)
        data["suggestion"] = (
            "Retry this saved-model comparison with "
            f"`AGENTCAD_DIFF_TIMEOUT_S={next_timeout:g} {command}`; "
            "do not rerun the CAD build or import."
        )
    elif status == "unavailable" and data.get("kernel") is not None:
        data["suggestion"] = (
            "Review comparison_3d.kernel, then run "
            f"`{command} --visual` to retain the independent projection "
            "comparison; an unavailable exact result does not mean the CAD "
            "build failed."
        )
    approximate = comparison.get("approximate_attempt", {})
    if approximate.get("status") == "timeout":
        timeout_s = approximate.get("timeout_s")
        next_timeout = max(60.0, float(timeout_s or 0) * 2)
        approximate["suggestion"] = (
            "Retry this saved-model comparison with "
            f"`AGENTCAD_APPROX_DIFF_TIMEOUT_S={next_timeout:g} {command}`; "
            "do not rerun the CAD build or import."
        )


def _resolve_version(manifest, ref):
    """Resolve a version reference (number or label) to a manifest version entry."""
    versions = manifest.get("versions", [])

    # Try as version number first
    try:
        num = int(ref)
        for v in versions:
            if v["version"] == num:
                return v
    except ValueError:
        pass

    # Try as label
    for v in versions:
        if v["label"] == ref:
            return v

    return None


def _load_version_meta(version_entry):
    """Load meta.json for a version entry."""
    path = get_project().version_dir(version_entry) / "meta.json"
    return json.loads(path.read_text())


def _compute_set_diff(old_keys, new_keys):
    """Compute added/removed/unchanged between two sets of keys."""
    old_set = set(old_keys)
    new_set = set(new_keys)
    return {
        "added": sorted(new_set - old_set),
        "removed": sorted(old_set - new_set),
        "unchanged": sorted(old_set & new_set),
    }


def _scalar_diff(old_val, new_val):
    """Return None if same, {from, to} if different."""
    if old_val == new_val:
        return None
    return {"from": old_val, "to": new_val}


def _looks_like_file_ref(ref):
    p = Path(ref).expanduser()
    return p.suffix.lower() in _CAD_FILE_SUFFIXES or "/" in ref or "\\" in ref


def _resolve_file_ref(ref):
    p = Path(ref).expanduser()
    return p if p.is_file() else None


def _load_file_shape_and_metrics(path):
    # CLI registration imports this module even for invalid `run` arguments.
    # Load OpenCascade only when a file comparison actually needs metrics.
    from agentcad.metrics import compute_metrics

    shape = load_cad_shape(path)
    return shape, compute_metrics(shape)


def _file_display_labels(path_a, path_b):
    """Keep repeated CAD filenames distinct in structured output."""
    if path_a.name != path_b.name:
        return path_a.name, path_b.name
    return (
        f"{path_a.parent.name}/{path_a.name}",
        f"{path_b.parent.name}/{path_b.name}",
    )


def _metric_changes(metrics_a, metrics_b):
    all_keys = sorted(set(metrics_a.keys()) | set(metrics_b.keys()))
    return {k: _scalar_diff(metrics_a.get(k), metrics_b.get(k)) for k in all_keys}


@click.command()
@click.argument("ref1")
@click.argument("ref2")
@click.option("--visual", is_flag=True, default=False, help="Open a visual side-by-side (or overlay) diff in the browser.")
@click.option("--overlay", is_flag=True, default=False, help="With --visual, use tinted overlay mode instead of side-by-side.")
@click.option("--no-daemon", is_flag=True, default=False, help="Skip daemon routing for this run, even if a daemon is running. Useful for debugging.")
@project_options
def diff(ref1, ref2, visual, overlay, no_daemon):
    """Compare two versions or CAD files.

    Closed solids return exact shared and directional occupied volumes when the
    native comparison succeeds. Exact failure automatically runs a bounded
    approximate voxel comparison; it reports resolution and error estimates and
    keeps exact diagnostics under comparison_3d.exact_attempt, including
    exact_attempt.kernel when native diagnostics exist.

    Exact work has a 30-second budget. Set AGENTCAD_DIFF_TIMEOUT_S=N to override
    it (0 disables the limit for diagnostics). Approximate work has its own 30s
    budget via AGENTCAD_APPROX_DIFF_TIMEOUT_S. Retry this saved diff for exact
    results; do not rerun the CAD build or import.
    """
    # Try routing through daemon. Exits before returning if reachable.
    argv = ["diff", ref1, ref2]
    if visual:
        argv.append("--visual")
    if overlay:
        argv.append("--overlay")
    maybe_route_through_daemon(argv, no_daemon=no_daemon)

    if visual:
        from agentcad.canonical_viewer import validate_project_for_view

        validate_project_for_view()

    file_a = _resolve_file_ref(ref1)
    file_b = _resolve_file_ref(ref2)
    if (
        file_a is not None
        or file_b is not None
        or _looks_like_file_ref(ref1)
        or _looks_like_file_ref(ref2)
    ):
        if file_a is None:
            click.echo(json.dumps({
                "command": "diff",
                "status": "error",
                "message": f"File '{ref1}' not found.",
            }))
            sys.exit(1)
        if file_b is None:
            click.echo(json.dumps({
                "command": "diff",
                "status": "error",
                "message": f"File '{ref2}' not found.",
            }))
            sys.exit(1)

        phase_recorder = ComparisonPhaseRecorder()
        try:
            with phase_recorder.observe("source_loading"):
                shape_a, metrics_a = _load_file_shape_and_metrics(file_a)
                shape_b, metrics_b = _load_file_shape_and_metrics(file_b)
        except ValueError as exc:
            click.echo(json.dumps({
                "command": "diff",
                "status": "error",
                "message": str(exc),
            }))
            sys.exit(1)

        from agentcad.solid_compare import compare_solid_volumes_with_fallback

        solid_comparison = None
        try:
            solid_comparison = compare_solid_volumes_with_fallback(
                shape_a,
                shape_b,
                phase_recorder=phase_recorder,
            )
            _add_exact_recovery_suggestion(
                solid_comparison.data,
                ref1,
                ref2,
            )
        except Exception:
            pass
        label_a, label_b = _file_display_labels(file_a, file_b)
        response = {
            "command": "diff",
            "status": "success",
            "v1": {"file": _relative_to_cwd(file_a), "label": label_a},
            "v2": {"file": _relative_to_cwd(file_b), "label": label_b},
            "changes": {
                "metrics": _metric_changes(metrics_a, metrics_b),
            },
            "comparison_phases": phase_recorder.entries,
        }
        if solid_comparison is not None:
            response["comparison_3d"] = solid_comparison.data

        if visual:
            _add_visual_response(
                response,
                file_a,
                file_b,
                overlay,
                solid_comparison=solid_comparison,
                phase_recorder=phase_recorder,
            )
        else:
            phase_recorder.finalize_pending("Visual comparison not requested.")

        click.echo(json.dumps(response))
        maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)
        return

    manifest = load_manifest(command="diff")

    v1_entry = _resolve_version(manifest, ref1)
    if v1_entry is None:
        click.echo(json.dumps({
            "command": "diff",
            "status": "error",
            "message": f"Version '{ref1}' not found",
        }))
        sys.exit(1)

    v2_entry = _resolve_version(manifest, ref2)
    if v2_entry is None:
        click.echo(json.dumps({
            "command": "diff",
            "status": "error",
            "message": f"Version '{ref2}' not found",
        }))
        sys.exit(1)

    phase_recorder = ComparisonPhaseRecorder()
    with phase_recorder.observe("source_loading"):
        meta1 = _load_version_meta(v1_entry)
        meta2 = _load_version_meta(v2_entry)

    # Compute changes
    changes = {
        "label": _scalar_diff(meta1.get("label"), meta2.get("label")),
        "status": _scalar_diff(meta1.get("status"), meta2.get("status")),
        "outputs": _compute_set_diff(
            meta1.get("outputs", {}).keys(),
            meta2.get("outputs", {}).keys(),
        ),
        "renders": _compute_set_diff(
            meta1.get("renders", {}).keys(),
            meta2.get("renders", {}).keys(),
        ),
    }

    # Compare metrics if present in either version
    m1 = meta1.get("metrics", {})
    m2 = meta2.get("metrics", {})
    if m1 or m2:
        all_keys = sorted(set(m1.keys()) | set(m2.keys()))
        changes["metrics"] = {
            k: _scalar_diff(m1.get(k), m2.get(k)) for k in all_keys
        }

    # Compare params if present in either version
    p1 = meta1.get("params", {})
    p2 = meta2.get("params", {})
    if p1 or p2:
        all_param_keys = sorted(set(p1.keys()) | set(p2.keys()))
        changes["params"] = {
            k: _scalar_diff(p1.get(k), p2.get(k)) for k in all_param_keys
        }

    # Compare parts if present in either version. Newer parts have a string
    # id, which is the machine reference. Legacy meta without id_source used
    # numeric positional IDs, so retain its name-first behavior.
    parts1_list = meta1.get("parts", [])
    parts2_list = meta2.get("parts", [])

    def _part_keys(parts):
        counts = {}
        for p in parts:
            n = p.get("name")
            if n is not None:
                counts[n] = counts.get(n, 0) + 1
        keys = []
        for p in parts:
            if "id_source" in p and p.get("id") is not None:
                keys.append(str(p["id"]))
                continue
            n = p.get("name")
            fallback = f"part_{p['id']}" if p.get("id") is not None else str(len(keys))
            keys.append(n if (n is not None and counts.get(n) == 1) else fallback)
        return keys

    k1 = _part_keys(parts1_list)
    k2 = _part_keys(parts2_list)
    parts1 = dict(zip(k1, parts1_list))
    parts2 = dict(zip(k2, parts2_list))
    if parts1 or parts2:
        id_changes = _compute_set_diff(parts1.keys(), parts2.keys())
        parts_changes = {
            "ids": id_changes,
            "names": id_changes,  # Backward-compatible alias for older callers.
        }
        shared = sorted(set(parts1.keys()) & set(parts2.keys()))
        for key in shared:
            p1_part = parts1[key]
            p2_part = parts2[key]
            part_diff = {
                "name": _scalar_diff(p1_part.get("name"), p2_part.get("name")),
                "color": _scalar_diff(p1_part.get("color"), p2_part.get("color")),
            }
            m1_metrics = p1_part.get("metrics", {})
            m2_metrics = p2_part.get("metrics", {})
            all_mkeys = sorted(set(m1_metrics.keys()) | set(m2_metrics.keys()))
            for k in all_mkeys:
                part_diff[k] = _scalar_diff(m1_metrics.get(k), m2_metrics.get(k))
            parts_changes[key] = part_diff
        changes["parts"] = parts_changes

    response = {
        "command": "diff",
        "status": "success",
        "v1": {"version": meta1["version"], "label": meta1["label"]},
        "v2": {"version": meta2["version"], "label": meta2["label"]},
        "changes": changes,
    }

    step_a = _find_step_path(v1_entry, meta1)
    step_b = _find_step_path(v2_entry, meta2)
    solid_comparison = None
    if step_a is not None and step_b is not None:
        try:
            from agentcad.solid_compare import compare_solid_volumes_with_fallback

            with phase_recorder.observe("source_loading"):
                shape_a = load_cad_shape(step_a)
                shape_b = load_cad_shape(step_b)
            solid_comparison = compare_solid_volumes_with_fallback(
                shape_a,
                shape_b,
                phase_recorder=phase_recorder,
            )
            _add_exact_recovery_suggestion(
                solid_comparison.data,
                ref1,
                ref2,
            )
            response["comparison_3d"] = solid_comparison.data
        except Exception:
            solid_comparison = None
    else:
        phase_recorder.skip(
            "exact_3d_comparison",
            "No STEP outputs were available for exact comparison.",
        )

    if visual:
        if step_a is None or step_b is None:
            click.echo(json.dumps({
                "command": "diff",
                "status": "error",
                "message": "Could not find STEP outputs for one or both versions.",
            }))
            sys.exit(1)
        _add_visual_response(
            response,
            step_a,
            step_b,
            overlay,
            solid_comparison=solid_comparison,
            phase_recorder=phase_recorder,
        )
    else:
        phase_recorder.finalize_pending("Visual comparison not requested.")

    response["comparison_phases"] = phase_recorder.entries

    click.echo(json.dumps(response))

    maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)


def _relative_to_cwd(path):
    if get_project().configured:
        return str(path.resolve())
    return str(path.relative_to(Path.cwd())) if path.is_relative_to(Path.cwd()) else str(path)


def _add_visual_response(
    response,
    step_a,
    step_b,
    overlay,
    *,
    solid_comparison=None,
    phase_recorder=None,
):
    from agentcad import project_viewer as live
    from agentcad.canonical_viewer import (
        build_viewer_context,
        ensure_project_for_view,
        resolve_recorded_version_assets,
        validate_project_for_view,
        viewer_capabilities,
        viewer_handoff_context,
    )
    from agentcad.commands.view import (
        _open_browser,
        _render_diff,
        _render_diff_overlay_png,
        _render_diff_png,
        _render_solid_comparison_artifacts,
        _resolve_to_glb_and_shape,
    )

    validate_project_for_view()
    glb_a, shape_a, err = _resolve_to_glb_and_shape(str(step_a))
    if err:
        click.echo(json.dumps({"command": "diff", "status": "error", "message": err}))
        sys.exit(1)
    glb_b, shape_b, err = _resolve_to_glb_and_shape(str(step_b))
    if err:
        click.echo(json.dumps({"command": "diff", "status": "error", "message": err}))
        sys.exit(1)

    layout, auto_initialized = ensure_project_for_view()
    out_dir = derived_dir("diff", step_a, step_b) if layout.configured else Path.cwd()
    png_path = None
    overlay_png_path = None
    volume_glb_path = None
    volume_png_path = None
    projection_comparison = None
    if phase_recorder is None:
        phase_recorder = ComparisonPhaseRecorder()
    if shape_a is not None and shape_b is not None:
        with phase_recorder.observe("comparison_rendering"):
            png_path, source_views = _render_diff_png(
                shape_a, shape_b, glb_a, glb_b, out_dir
            )
        with phase_recorder.observe("projection_comparison"):
            overlay_png_path, projection_comparison = _render_diff_overlay_png(
                shape_a,
                shape_b,
                glb_a,
                glb_b,
                out_dir,
                source_views=source_views,
            )
        if (
            solid_comparison is None
            and phase_recorder.entries["exact_3d_comparison"].get("status")
            == "pending"
        ):
            from agentcad.solid_compare import compare_solid_volumes_with_fallback

            try:
                solid_comparison = compare_solid_volumes_with_fallback(
                    shape_a,
                    shape_b,
                    phase_recorder=phase_recorder,
                )
                _add_exact_recovery_suggestion(
                    solid_comparison.data,
                    step_a,
                    step_b,
                )
                response["comparison_3d"] = solid_comparison.data
            except Exception:
                pass
        if solid_comparison is not None and solid_comparison.available:
            with phase_recorder.observe("difference_artifact_export") as phase:
                volume_glb_path, volume_png_path = (
                    _render_solid_comparison_artifacts(
                        solid_comparison,
                        glb_a,
                        glb_b,
                        out_dir,
                    )
                )
                if volume_glb_path is None and volume_png_path is None:
                    phase.status = "unavailable"
                    phase.message = "3D difference artifacts were not available."
        else:
            phase_recorder.skip(
                "difference_artifact_export",
                "3D comparison produced no exportable geometry.",
            )
    else:
        phase_recorder.skip(
            "comparison_rendering", "Loaded inputs did not include B-rep shapes."
        )
        phase_recorder.skip(
            "projection_comparison", "Loaded inputs did not include B-rep shapes."
        )
        phase_recorder.skip(
            "difference_artifact_export",
            "Loaded inputs did not include B-rep shapes.",
        )

    recorded_a = resolve_recorded_version_assets(layout, step_a)
    recorded_b = resolve_recorded_version_assets(layout, step_b)
    label_a = recorded_a["label"] if recorded_a and recorded_a.get("label") else None
    label_b = recorded_b["label"] if recorded_b and recorded_b.get("label") else None
    diff_label = f"{label_a or glb_a.name} vs {label_b or glb_b.name}"
    view_id = live.make_view_id()
    diff_context = build_viewer_context(
        root=layout.build_root,
        label=diff_label,
        kind="diff",
        version=recorded_b["version"] if recorded_b else None,
        view_id=view_id,
        models={
            "a": {
                "version": recorded_a["version"] if recorded_a else None,
                "label": label_a or glb_a.name,
                "source": layout.response_path(Path(step_a)),
            },
            "b": {
                "version": recorded_b["version"] if recorded_b else None,
                "label": label_b or glb_b.name,
                "source": layout.response_path(Path(step_b)),
            },
        },
        ensure_live_url=True,
    )

    with phase_recorder.observe("viewer_generation"):
        html_path, snapshot_url, mode = _render_diff(
            glb_a,
            glb_b,
            overlay=overlay,
            out_dir=out_dir,
            diff_side_png=png_path,
            diff_overlay_png=overlay_png_path,
            diff_volume_png=volume_png_path,
            parts=recorded_b["parts"] if recorded_b else None,
            groups=recorded_b["groups"] if recorded_b else None,
            previous_parts=recorded_a["parts"] if recorded_a else None,
            viewer_context=diff_context,
            label_a=label_a,
            label_b=label_b,
        )

    project_viewer = live.handoff_view(
        layout.build_root,
        html_path,
        label=diff_label,
        kind="diff",
        view_id=view_id,
        metadata={"mode": mode},
        open_browser=True,
    )
    canonical_url = project_viewer.get("url")
    if not canonical_url:
        _open_browser(snapshot_url)

    visual_resp = {
        "mode": mode,
        "html": _relative_to_cwd(html_path),
        "url": canonical_url or snapshot_url,
        "snapshot_url": snapshot_url,
        "project_viewer": project_viewer,
        "viewer_capabilities": viewer_capabilities(
            project_viewer,
            has_b=True,
            has_parts=bool(
                (recorded_b and recorded_b.get("parts"))
                or (recorded_a and recorded_a.get("parts"))
            ),
            has_agent_view=bool(png_path or overlay_png_path or volume_png_path),
        ),
        "context": viewer_handoff_context(
            layout,
            version=recorded_b["version"] if recorded_b else None,
            label=diff_label,
        ),
    }

    if png_path is not None:
        visual_resp["png"] = _relative_to_cwd(png_path)
    if overlay_png_path is not None:
        visual_resp["overlay_png"] = _relative_to_cwd(overlay_png_path)
    if projection_comparison is not None:
        visual_resp["projection_comparison"] = projection_comparison
    if volume_glb_path is not None:
        visual_resp["volume_glb"] = _relative_to_cwd(volume_glb_path)
    if volume_png_path is not None:
        visual_resp["volume_png"] = _relative_to_cwd(volume_png_path)

    if auto_initialized:
        visual_resp["project_initialized"] = True
        response["project_initialized"] = True

    response["visual"] = visual_resp


def _find_step_path(version_entry, meta):
    """Resolve the STEP file path for a version, preferring meta.outputs.step."""
    step_rel = meta.get("outputs", {}).get("step")
    if step_rel:
        p = get_project().artifact_path(step_rel)
        if p.exists():
            return p
    # Fallback: version_dir/output.step
    version_dir = get_project().version_dir(version_entry)
    fallback = version_dir / "output.step"
    return fallback if fallback.exists() else None
