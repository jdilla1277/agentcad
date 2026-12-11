"""`agentcad import` — adopt a CAD file as a versioned baseline.

Phase 1b of the M60 edit journey. Tier 0 only (STEP / STP / BREP); other
formats get the same polite-no responses we already produce in `inspect`.
On success, produces the same v{N}_{label}/ layout `run` produces, plus
`source.{ext}` for provenance — so every existing command (diff, render,
view, inspect) works unchanged on imported versions.
"""
import hashlib
import json
import math
import shutil
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

import click
from agentcad.project import get_project, project_options

from agentcad import __version__
from agentcad import file_detect
from agentcad.commands._daemon_routing import (
    maybe_route_through_daemon,
    maybe_spawn_daemon_for_next_run,
)
from agentcad.commands.init import _bootstrap_manifest
from agentcad.runners import dispatch
from agentcad.comparison_phases import ComparisonPhaseRecorder
from agentcad.manifest import MANIFEST_FILE
from agentcad.native_io import silence_native_stdout
from agentcad.change_retention import change_options
from agentcad.inspection_delivery import delivery_options, forward_options
from agentcad.experimental_inspect import option as inspect_option, enabled as inspect_enabled, ordinary_semantic


@click.command("import", short_help="Import a CAD file as a versioned baseline.")
@click.argument("file")
@click.option("--label", default=None, help="Label override (default: filename stem).")
@click.option(
    "--init", "init_flag", is_flag=True,
    help="Bootstrap a manifest if none exists in the selected build directory.",
)
@click.option(
    "--view/--no-view", "open_view", default=True,
    help="Open or reuse the live project viewer after a successful import (default on). Its stable URL follows completed builds.",
)
@click.option(
    "--diff/--no-diff",
    "auto_diff",
    default=True,
    help=(
        "Automatically compare against the previous successful version "
        "(default on). --no-diff skips automatic comparison; explicit "
        "`agentcad diff` remains available."
    ),
)
@click.option(
    "--runtime",
    default=None,
    type=click.Choice(["cadquery", "build123d"]),
    help=(
        "Pin the CAD engine of the manifest bootstrapped by --init, and so of "
        "the edit.py scaffold. Mirrors `agentcad init --runtime`. Only valid "
        "together with --init: an existing manifest already records its "
        "runtime. Defaults to build123d."
    ),
)
@click.option(
    "--validation-profile",
    type=click.Choice(["deliverable", "kernel"]),
    default="deliverable",
    show_default=True,
    help=(
        "Which validation gates the import. 'deliverable' requires the kernel "
        "check, closed shells, and a manifold mesh; 'kernel' restores the "
        "kernel-only check for intentional surfaces or sheet bodies."
    ),
)
@click.option("--no-daemon", is_flag=True, default=False, help="Skip daemon routing for this run, even if a daemon is running. Useful for debugging.")
@click.option("--inspection-image/--no-inspection-image", default=True, help="Prepare overall and sampled inspection media (default on). Retrieve other IDs later.")
@click.option("--report/--no-report", "show_report", default=True, help="Include the compact inspection report (default on). --no-report keeps its saved bundle.")
@click.option("--max-images", type=click.IntRange(min=0, max=9), default=9, show_default=True, help="Maximum inspection images to prepare, including the overall sheet.")
@click.option("--text-budget", type=click.IntRange(min=1), default=2000, show_default=True, help="Report preparation token allowance, separate from whole-response delivery limits.")
@click.option("--idempotency-key", default=None, help="Reuse this key and identical source/options to recover an import without creating another version. Scoped to the selected build root.")
@click.option("--inspection-background", is_flag=True, help="Run inspection analysis in a detached local worker; core import still completes before returning.")
@click.option("--inspection-wait-timeout", type=click.FloatRange(min=0), default=None, help="Stop waiting for inspection after these seconds; its worker continues. Does not limit core import or legacy preview work.")
@inspect_option
@project_options
@delivery_options
@change_options
def import_cmd(file, label, init_flag, open_view, auto_diff, runtime, validation_profile, no_daemon, inspection_image,
               show_report, max_images, text_budget, idempotency_key, inspection_background, inspection_wait_timeout):
    """Import a CAD file (STEP/STP/BREP) as a versioned baseline.

    With --stage, retain and check the candidate without accepting a baseline.
    Inspect change.geometry or view its revision, then explicitly promote it.

    The imported file becomes v_N in the manifest with full provenance
    tracking. Every other command (run, diff, render, view) works on it
    just like a scripted version.

    Imports prepare typed geometry IDs, a compact inspection report and sampled
    four-view images by default. Use --no-report or --no-inspection-image to
    control delivery; complete inventories and per-ID views remain retrievable.
    """
    # Try routing through daemon. Exits before returning if reachable.
    if inspection_background and inspection_wait_timeout is not None:
        raise click.UsageError("Choose --inspection-background or --inspection-wait-timeout.")
    if inspection_wait_timeout is not None and not math.isfinite(inspection_wait_timeout):
        raise click.BadParameter("Use a finite number of seconds.", param_hint="--inspection-wait-timeout")
    argv = ["import", file]
    if label:
        argv.extend(["--label", label])
    if init_flag:
        argv.append("--init")
    if runtime:
        argv.extend(["--runtime", runtime])
    if not open_view:
        argv.append("--no-view")
    if not auto_diff:
        argv.append("--no-diff")
    if not inspection_image and (inspect_enabled() or click.get_current_context().get_parameter_source("inspection_image") == click.core.ParameterSource.COMMANDLINE):
        argv.append("--no-inspection-image")
    if not show_report and (inspect_enabled() or click.get_current_context().get_parameter_source("show_report") == click.core.ParameterSource.COMMANDLINE):
        argv.append("--no-report")
    if max_images != 9:
        argv.extend(["--max-images", str(max_images)])
    if text_budget != 2000:
        argv.extend(["--text-budget", str(text_budget)])
    if validation_profile != "deliverable":
        argv.extend(["--validation-profile", validation_profile])
    if idempotency_key is not None:
        argv.extend(["--idempotency-key", idempotency_key])
    if inspection_background:
        argv.append("--inspection-background")
    if inspection_wait_timeout is not None:
        argv.extend(["--inspection-wait-timeout", str(inspection_wait_timeout)])
    from agentcad.change_retention import forward_check_options
    forward_check_options(argv)
    forward_options(argv)
    maybe_route_through_daemon(argv, no_daemon=no_daemon)

    def execute():
        return _import_impl(file, label, init_flag, open_view, auto_diff, runtime,
                            validation_profile, no_daemon, inspection_image,
                            show_report, max_images, text_budget, inspection_background, inspection_wait_timeout)

    if idempotency_key is not None:
        from agentcad.import_requests import ImportRequest

        semantic = {
            **ordinary_semantic(),
            "label": _safe_label(Path(file).stem if label is None else label),
            "runtime": runtime, "validation_profile": validation_profile,
            "open_view": open_view, "auto_diff": auto_diff,
            "inspection_image": inspection_image, "show_report": show_report,
            "max_images": max_images, "text_budget": text_budget,
        }
        ctx = click.get_current_context()
        # Keep existing keys compatible when no explicit checks were requested.
        # Bind declarations by content, so edits to the same file cannot replay
        # a result evaluated against different requirements.
        if "change_requirements" in ctx.meta:
            semantic["requirements"] = ctx.meta["change_requirements"]
        if ctx.meta.get("change_defer_checks"):
            semantic["defer_checks"] = True
        if ctx.meta.get("change_stage"):
            semantic["stage"] = True
        ImportRequest(idempotency_key, file=file, semantic=semantic).run(execute)
        # Fork only after the request's execution lock has been released.
        maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)
    else:
        execute()


def _import_impl(file, label, init_flag, open_view, auto_diff, runtime,
                 validation_profile, no_daemon, inspection_image,
                 show_report, max_images, text_budget, inspection_background=False, inspection_wait_timeout=None):
    # --runtime pins only the manifest that --init creates. Refuse it when a
    # manifest already exists even if --init was also passed: --init is a
    # no-op in that case, so accepting the flag would silently ignore the
    # requested runtime and recreate the wrong-engine footgun this option
    # exists to remove.
    manifest_path = get_project().manifest_path
    if runtime and manifest_path.exists():
        _emit({
            "command": "import", "status": "error",
            "message": (
                f"--runtime only applies when --init creates a new "
                f"{MANIFEST_FILE}; the manifest already exists."
            ),
            "suggestion": (
                f"Run `agentcad import {file}` to use the project's recorded "
                f"runtime, or use `agentcad import --init --runtime {runtime} "
                f"{file}` in a fresh directory. To override the engine for one "
                f"script, use `agentcad run --runtime {runtime} <script>`."
            ),
        }, exit_code=1)
        return

    if runtime and not init_flag:
        _emit({
            "command": "import", "status": "error",
            "message": f"--runtime requires --init to create {MANIFEST_FILE}.",
            "suggestion": (
                f"Use `agentcad import --init --runtime {runtime} {file}` to "
                "bootstrap the project and import in one command."
            ),
        }, exit_code=1)
        return

    file_path = click.get_current_context().meta.get("import_request_source", Path(file))
    original_filename = Path(file).name

    def _pin_source(path):
        from agentcad.change_retention import begin_change
        if (not manifest_path.is_file() or path.suffix.lower() not in (".step", ".stp", ".brep")
                or not path.is_file()):
            return path
        try:
            source = path.read_bytes()
        except OSError:
            return path  # File detection supplies the existing actionable error.
        attempt = begin_change(
            command="import", label=_safe_label(label or Path(file).stem or "import"),
            source=source, source_name=original_filename,
            model={"command": "import", "validation_profile": validation_profile,
                   "runtime": runtime},
        )
        return attempt.source_path if attempt else path

    file_path = _pin_source(file_path)

    # 1. Sniff the file type. Tier 0 only.
    detection = file_detect.detect_file_type(file_path)
    if detection["category"] != file_detect.TIER0_BREP:
        _emit_non_tier0(file, detection)
        return

    # 2. Manifest handling.
    if not manifest_path.exists():
        if init_flag:
            # Same guard as `agentcad init`: refuse to pin a runtime whose
            # engine is not installed (the CadQuery extra is optional).
            if runtime:
                try:
                    dispatch.require_runtime_available(runtime)
                except ValueError as exc:
                    _emit({
                        "command": "import", "status": "error",
                        "message": str(exc),
                    }, exit_code=1)
                    return
            _bootstrap_manifest(runtime=runtime)
        else:
            _emit({
                "command": "import", "status": "error",
                "message": f"{MANIFEST_FILE} not found in current directory.",
                "suggestion": (
                    f"Run `agentcad init` first, or use "
                    f"`agentcad import --init {file}` to bootstrap a manifest "
                    "and import in one command."
                ),
            }, exit_code=1)
            return

    manifest = get_project().read_manifest()
    versions = manifest.get("versions", [])
    # --init may only now have created the manifest; pin before any parser or
    # validator reads source bytes. Reuse an already retained source otherwise.
    file_path = _pin_source(file_path)

    # 3. Resolve the label. Version numbers are reserved atomically only after
    # parsing/metrics establish whether this is valid or diagnostic output.
    if label is None:
        label = Path(file).stem or "import"
    label = _safe_label(label)
    ext = file_path.suffix.lower()

    # 4. Read the shape via the consolidated loader. It silences fd-1
    #    around the OCCT call and raises a clean ValueError with an
    #    agent-actionable message on empty compounds / null shapes /
    #    parser failures.
    source_document = None
    assembly_warning = None
    try:
        from agentcad.step_io import load_cad_shape
        if ext in (".step", ".stp"):
            from agentcad.step_assembly import read_step_assembly
            try:
                source_document = read_step_assembly(file_path)
                topo_shape = source_document.shape
            except ValueError as exc:
                assembly_warning = f"Source assembly metadata unavailable: {exc}"
                topo_shape = load_cad_shape(file_path)
        else:
            topo_shape = load_cad_shape(file_path)
    except Exception as exc:
        # load_cad_shape's message is already complete (what + why + what to
        # do) — don't wrap it with another sentence that duplicates content.
        _emit({
            "command": "import", "status": "malformed",
            "format_detected": detection.get("format"),
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": str(exc),
            "suggestion": (
                "If re-exporting from your CAD tool doesn't help, "
                "run `agentcad inspect <file>` for more diagnostic detail."
            ),
        }, exit_code=1)
        return

    # 5. Aggregate metrics and final validity are core work. Invalid geometry
    # is preserved for diagnosis but never normalized, previewed, or made
    # current.
    from agentcad.core_build import (
        invalid_geometry_payload,
        reliability_warning,
        validated_metrics,
        validation_warning,
    )

    with silence_native_stdout():
        metrics, validation = validated_metrics(
            topo_shape, profile=validation_profile, source_path=file_path
        )
    undetermined = validation_warning(validation) or reliability_warning(metrics)

    invalid_response = invalid_geometry_payload("import", metrics, validation)
    if invalid_response is not None:
        from agentcad.versioning import commit_version, reserve_version

        reservation = reserve_version(get_project().build_root, label, suffix="_invalid")
        version_num = reservation.number
        invalid_dir_name = reservation.dir_name
        invalid_dir = reservation.path
        source_copy = invalid_dir / f"source{ext}"
        try:
            shutil.copy2(str(file_path), str(source_copy))
        except OSError as exc:
            shutil.rmtree(invalid_dir, ignore_errors=True)
            _emit({
                "command": "import", "status": "error",
                "format_detected": detection.get("format"),
                "message": f"Could not copy source file: {exc}",
            }, exit_code=1)
            return

        invalid_meta = {
            **invalid_response,
            "version_recorded": True,
            "version": version_num,
            "label": label,
            "source": "import",
            "original_filename": original_filename,
            "sha256": hashlib.sha256(file_path.read_bytes()).hexdigest(),
            "tool_version": __version__,
            "created": datetime.now(timezone.utc).isoformat(),
            "outputs": {"source": f"{invalid_dir_name}/source{ext}"},
        }
        from agentcad.change_retention import prepare_change
        from agentcad.import_requests import mark_core
        mark_core(invalid_meta)
        try:
            prepare_change(invalid_meta)
        except Exception:
            shutil.rmtree(invalid_dir, ignore_errors=True)
            raise
        commit_version(reservation, invalid_meta, {
            "version": version_num,
            "label": label,
            "status": "invalid_geometry",
            "source": "import",
            "path": f"{invalid_dir_name}/",
            **({"import_request": invalid_meta["import_request"]} if "import_request" in invalid_meta else {}),
        }, advance_current=False)
        _emit({**invalid_meta, "path": f"{invalid_dir_name}/"}, exit_code=1)
        return

    # 6. Materialize provenance only after the input has parsed and passed
    # validity. Parser errors do not consume a version.
    from agentcad.versioning import reserve_version

    from agentcad.change_retention import assess_change
    # Normalize once: requirements and delivery must use the same STEP bytes,
    # including source assembly placement and metadata.
    from agentcad.change_retention import current_attempt
    attempt = current_attempt()
    diagnostic = None
    if attempt:
        diagnostic = attempt.directory / "import-normalized.step"
        from agentcad.change_retention import capture_geometry
        try:
            with silence_native_stdout():
                _export_step(source_document or topo_shape, diagnostic)
        finally:
            capture_geometry(diagnostic)
        from agentcad.step_io import load_cad_shape
        with silence_native_stdout():
            metrics, validation = validated_metrics(load_cad_shape(diagnostic), profile=validation_profile,
                                                     source_path=diagnostic)
        blocked = assess_change({"command": "import", "status": "success", "metrics": metrics,
                                 "validation": validation, "validation_profile": validation_profile}, diagnostic)
        if blocked:
            diagnostic.unlink(missing_ok=True)
            _emit(blocked, exit_code=0 if blocked["status"] == "staged" else 1)
            return

    reservation = reserve_version(get_project().build_root, label)
    version_num = reservation.number
    dir_name = reservation.dir_name
    version_dir = reservation.path
    source_copy = version_dir / f"source{ext}"
    try:
        shutil.copy2(str(file_path), str(source_copy))
    except OSError as exc:
        shutil.rmtree(version_dir, ignore_errors=True)
        _emit({
            "command": "import", "status": "error",
            "format_detected": detection.get("format"),
            "message": f"Could not copy source file: {exc}",
        }, exit_code=1)
        return

    # 7. Re-export normalized output.step. Every other command reads this,
    #    so we standardize on STEP regardless of input format.
    try:
        with silence_native_stdout():
            if diagnostic is not None:
                shutil.move(str(diagnostic), str(version_dir / "output.step"))
            else:
                _export_step(source_document or topo_shape, version_dir / "output.step")

    except Exception as exc:
        from agentcad.change_retention import capture_geometry
        capture_geometry(version_dir / "output.step")
        shutil.rmtree(version_dir, ignore_errors=True)
        _emit({
            "command": "import", "status": "malformed",
            "format_detected": detection.get("format"),
            "message": f"Imported the file but couldn't re-export to STEP: {exc}",
            "suggestion": "Geometry may have non-manifold features; try cleaning the source.",
        }, exit_code=1)
        return

    # Core build boundary: source loading, metrics, validity, provenance copy,
    # and normalized STEP export have succeeded. Commit before visual work.
    from agentcad.core_build import ArtifactLifecycle
    from agentcad.versioning import commit_version

    prev = _find_prev_success(versions)
    has_previous_step = bool(
        prev
        and (get_project().version_dir(prev) / "output.step").exists()
    )

    def _artifact_state(enabled, skipped_message):
        if enabled:
            return {"status": "pending"}
        return {"status": "skipped", "message": skipped_message}

    sha256 = hashlib.sha256(file_path.read_bytes()).hexdigest()
    created = datetime.now(timezone.utc).isoformat()
    meta = {
        "command": "import",
        "status": "success",
        "core": {"status": "success", "committed_at": created},
        "version": version_num,
        "label": label,
        "source": "import",
        "original_filename": original_filename,
        "sha256": sha256,
        "tool_version": __version__,
        "created": created,
        "outputs": {
            "step": f"{dir_name}/output.step",
            "source": f"{dir_name}/source{ext}",
        },
        "metrics": metrics,
        "validation": validation,
        "validation_profile": validation_profile,
        "artifacts": {
            "preview": {"status": "pending"},
            "viewer_glb": {"status": "pending"},
            "diff": _artifact_state(
                auto_diff and has_previous_step,
                (
                    "Automatic comparison disabled with --no-diff."
                    if not auto_diff
                    else "No previous successful STEP to compare."
                ),
            ),
            "viewer": {"status": "pending"},
            "browser": _artifact_state(
                open_view, "Browser launch disabled with --no-view."
            ),
            "edit_scaffold": {"status": "pending"},
            "geometry_manifest": {"status": "pending"},
            "inspection_image": {"status": "pending"},
            "inspection_report": {"status": "pending"},
        },
    }
    if not inspect_enabled():
        for name in ("geometry_manifest", "inspection_image", "inspection_report"):
            meta["artifacts"].pop(name)
    comparison_enabled = auto_diff and has_previous_step
    if comparison_enabled:
        meta["comparison_phases"] = ComparisonPhaseRecorder().entries
    from agentcad.change_retention import prepare_change
    from agentcad.import_requests import mark_core
    mark_core(meta)
    try:
        prepare_change(meta, geometry=version_dir / "output.step")
    except Exception:
        shutil.rmtree(version_dir, ignore_errors=True)
        raise
    from agentcad.change_promotion import PromotionRefused
    try:
        commit_version(reservation, meta, {
            "version": version_num,
            "label": label,
            "status": "success",
            "source": "import",
            "path": f"{dir_name}/",
            **({"import_request": meta["import_request"]} if "import_request" in meta else {}),
        }, advance_current=True)
    except PromotionRefused as exc:
        shutil.rmtree(version_dir, ignore_errors=True)
        _emit({**exc.payload("import"), "label": label}, exit_code=1)
        return
    lifecycle = ArtifactLifecycle(version_dir / "meta.json", meta)
    if assembly_warning:
        lifecycle.add_warning(assembly_warning)
    comparison_recorder = None
    if comparison_enabled:
        comparison_recorder = ComparisonPhaseRecorder(
            lifecycle.meta["comparison_phases"],
            persist=lifecycle.persist,
        )

    def _attempt_artifact(name, callback):
        try:
            value = callback()
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            lifecycle.set_artifact(name, "failed", message=message)
            lifecycle.add_warning(
                f"Optional {name} work failed; core STEP remains successful: {message}"
            )
            return False, None
        lifecycle.set_artifact(name, "success")
        return True, value

    manifest_ok, geometry_data = False, None
    if inspect_enabled():
        # Issue identities from normalized geometry after the usable core is
        # committed, before optional rendering. A failed inventory cannot erase it.
        from agentcad.geometry_manifest import create_manifest, summary as geometry_summary

        manifest_ok, geometry_data = _attempt_artifact(
            "geometry_manifest",
            lambda: create_manifest(version_dir / "output.step", version_num, source={
                "sha256": sha256, "filename": original_filename,
                "length_units": list(source_document.source_length_units) if source_document else [],
                "assembly_metadata": "preserved_source_document" if source_document else "derived_normalized_geometry",
            }),
        )
        if manifest_ok:
            lifecycle.meta["outputs"]["geometry_manifest"] = f"{dir_name}/geometry_manifest.json"
            lifecycle.meta["geometry_manifest"] = geometry_summary(
                Path(get_project().response_path(version_dir / "output.step")), geometry_data,
            )
            lifecycle.persist()

    # 10. Edit scaffold — write `edit.py` if absent, so the agent has a
    #     templated starting point. The scaffold must match the project's
    #     pinned runtime (b3d uses the M60 edit helpers, cq uses the
    #     kernel-neutral `importers.importStep` fallback documented in
    #     `agentcad docs editing`).
    project_rt = manifest.get("runtime") or dispatch.DEFAULT_RUNTIME
    scaffold_path = get_project().project_root / "edit.py"
    scaffold_written = False
    if not scaffold_path.exists():
        def _write_scaffold():
            scaffold_path.write_text(
                _edit_scaffold(
                    get_project().response_path(version_dir), original_filename, label, project_rt,
                    build_dir=str(get_project().build_root) if get_project().configured else None,
                    geometry_manifest=manifest_ok,
                ),
                encoding="utf-8",
            )

        scaffold_written, _ = _attempt_artifact(
            "edit_scaffold", _write_scaffold
        )
        if scaffold_written:
            lifecycle.meta["scaffold"] = "edit.py"
            lifecycle.persist()
    else:
        lifecycle.set_artifact(
            "edit_scaffold", "skipped", message="edit.py already exists."
        )


    # Build reusable analysis and a bounded sample catalogue. Media failures
    # are recorded individually and cannot undo the committed core/scaffold.
    inspection_payload = None
    if inspect_enabled():
        if manifest_ok:
            from agentcad.inspection_jobs import request_report

            def publish_job(job):
                # Recovery must discover the same job even if the caller dies
                # during analysis, before any report can be returned.
                lifecycle.meta["inspection_job"] = job
                lifecycle.persist()

            report_ok, job_result = _attempt_artifact(
                "inspection_report", lambda: request_report(
                    version_dir / "output.step", version_dir, get_project(), images=inspection_image,
                    max_images=max_images, text_budget=text_budget if show_report else 2000,
                    meta=lifecycle.meta, background=inspection_background, wait_timeout=inspection_wait_timeout,
                    on_prepared=publish_job,
                ),
            )
            report_result = None
            if report_ok:
                job, report_result, wait_expired = job_result
                lifecycle.meta["inspection_job"] = job
                lifecycle.meta["inspection_wait_expired"] = wait_expired
                if report_result is None:
                    lifecycle.set_artifact("inspection_report", job["status"], message="Use inspection_job.actions to wait, resume or cancel analysis.")
                    lifecycle.set_artifact("inspection_image", job["status"], message="Inspection images are managed by the durable job.")
                    lifecycle.persist()
            if report_result is not None:
                inspection_payload, prepared = report_result

                def relative(path):
                    return Path(path).resolve().relative_to(get_project().build_root).as_posix()

                lifecycle.meta["outputs"]["inspection_report"] = relative(prepared["report"])
                lifecycle.meta["outputs"]["inspection_bundle"] = relative(prepared["bundle"])
                overall = next((row for row in prepared["media"] if row["id"] == "overall"), None)
                if overall:
                    image_path = Path(overall["png"])
                    if not image_path.is_absolute():
                        image_path = get_project().project_root / image_path
                    png_path = relative(image_path)
                    lifecycle.meta["outputs"]["inspection_image"] = png_path
                    lifecycle.meta["inspection_image"] = {
                        "png": png_path, "metadata": relative(image_path.with_suffix(".json")),
                        "manifest_id": geometry_data["manifest_id"],
                        "labeled_ids": [row["id"] for group in prepared["analysis"]["samples"].values() for row in group],
                        "labels_complete": False, "size": [1024, 1024],
                    }
                    lifecycle.set_artifact("inspection_image", "success")
                elif not inspection_image or max_images == 0:
                    lifecycle.set_artifact("inspection_image", "skipped", message="Inspection images disabled or capped at zero.")
                else:
                    lifecycle.set_artifact("inspection_image", "failed", message="Overall image unavailable; see inspection bundle omissions.")
                lifecycle.persist()
            elif not report_ok:
                lifecycle.set_artifact("inspection_image", "skipped", message="Inspection analysis unavailable.")
        else:
            lifecycle.set_artifact("inspection_report", "skipped", message="Geometry manifest was unavailable.")
            lifecycle.set_artifact("inspection_image", "skipped", message="Geometry manifest was unavailable.")

    # 8. Visual artifacts (preview, glb, viewer).
    from agentcad.render import render_composite_4view
    from agentcad.export import export_glb
    from agentcad.commands.view import _render_unified

    preview_path = version_dir / "preview.png"

    def _render_preview():
        with silence_native_stdout():
            render_composite_4view(topo_shape, preview_path, per_view_size=512)

    preview_ok, _ = _attempt_artifact("preview", _render_preview)
    if preview_ok:
        lifecycle.meta["preview"] = f"{dir_name}/preview.png"
        lifecycle.persist()

    glb_path = version_dir / "output.glb"
    def _export_viewer_glb():
        with silence_native_stdout():
            export_glb(topo_shape, str(glb_path))

    glb_ok, _ = _attempt_artifact("viewer_glb", _export_viewer_glb)
    if glb_ok:
        lifecycle.meta["outputs"]["glb"] = f"{dir_name}/output.glb"
        lifecycle.persist()

    # 8. Auto-diff against most recent successful prior version.
    diff_meta = None
    if comparison_recorder is not None:
        prev_step = get_project().version_dir(prev) / "output.step"
        prev_shape = None
        try:
            with comparison_recorder.observe("source_loading"):
                from agentcad.step_io import load_cad_shape
                prev_shape = load_cad_shape(prev_step)
        except Exception as exc:
            lifecycle.add_warning(
                "Could not load the prior comparison source; core STEP remains "
                f"successful: {type(exc).__name__}: {exc}"
            )

        if prev_shape is not None:
            from agentcad.render import (
                render_comparison_source_views,
                render_diff_overlay,
                render_diff_side_by_side,
            )

            diff_meta = {"against": prev["label"]}
            side = version_dir / "diff_side.png"
            overlay = version_dir / "diff_overlay.png"
            source_views = None
            try:
                with comparison_recorder.observe("comparison_rendering"):
                    source_views = render_comparison_source_views(
                        prev_shape,
                        topo_shape,
                        per_view_size=512,
                    )
                    render_diff_side_by_side(
                        prev_shape, topo_shape, prev["label"], label,
                        side, width=512, height=512,
                        source_views=source_views,
                    )
                diff_meta["side_by_side"] = f"{dir_name}/diff_side.png"
            except Exception as exc:
                lifecycle.add_warning(
                    "Could not render the side-by-side comparison; core STEP "
                    f"remains successful: {type(exc).__name__}: {exc}"
                )

            try:
                if source_views is None:
                    raise RuntimeError(
                        "Comparison source views were unavailable."
                    )
                with comparison_recorder.observe("projection_comparison"):
                    comparison = render_diff_overlay(
                        prev_shape, topo_shape, prev["label"], label,
                        overlay, width=1024, height=1024,
                        source_views=source_views,
                    )
                diff_meta["overlay"] = f"{dir_name}/diff_overlay.png"
                diff_meta["projection_comparison"] = comparison
            except Exception as exc:
                lifecycle.add_warning(
                    "Could not compute the 2D projection comparison; core STEP "
                    f"remains successful: {type(exc).__name__}: {exc}"
                )

            solid_comparison = None
            try:
                from agentcad.solid_compare import (
                    compare_solid_volumes_with_fallback,
                )

                solid_comparison = compare_solid_volumes_with_fallback(
                    prev_shape,
                    topo_shape,
                    phase_recorder=comparison_recorder,
                )
                diff_meta["comparison_3d"] = solid_comparison.data
            except Exception as exc:
                lifecycle.add_warning(
                    "Could not compute the exact 3D comparison; core STEP "
                    f"remains successful: {type(exc).__name__}: {exc}"
                )

            if solid_comparison is not None and solid_comparison.available:
                try:
                    from agentcad.solid_compare import (
                        write_solid_comparison_artifacts,
                    )

                    with comparison_recorder.observe(
                        "difference_artifact_export"
                    ) as phase:
                        volume_glb = version_dir / "diff_volume.glb"
                        volume_png = version_dir / "diff_volume.png"
                        written = write_solid_comparison_artifacts(
                            solid_comparison,
                            volume_glb,
                            volume_png,
                        )
                        if not written:
                            phase.status = "unavailable"
                            phase.message = (
                                "3D difference artifacts were not available."
                            )
                    if written:
                        diff_meta["volume_glb"] = (
                            f"{dir_name}/diff_volume.glb"
                        )
                        diff_meta["volume_png"] = (
                            f"{dir_name}/diff_volume.png"
                        )
                except Exception as exc:
                    lifecycle.add_warning(
                        "Could not write 3D volume comparison artifacts; core "
                        "STEP remains successful: "
                        f"{type(exc).__name__}: {exc}"
                    )
            else:
                comparison_recorder.skip(
                    "difference_artifact_export",
                    "Exact 3D comparison produced no exportable geometry.",
                )

        comparison_recorder.finalize_pending(
            "Skipped because an earlier comparison phase was unavailable."
        )
        useful_diff = bool(diff_meta and any(
            key in diff_meta
            for key in (
                "side_by_side",
                "overlay",
                "projection_comparison",
                "comparison_3d",
            )
        ))
        if not useful_diff:
            lifecycle.set_artifact(
                "diff",
                "unavailable",
                message="Comparison artifacts could not be generated.",
            )
        else:
            lifecycle.meta["diff"] = diff_meta
            lifecycle.set_artifact("diff", "success")

    # 9. Unified viewer HTML.
    prev_glb = None
    if auto_diff and prev is not None:
        cand = get_project().version_dir(prev) / "output.glb"
        if cand.exists():
            prev_glb = cand
    from agentcad.canonical_viewer import (
        build_viewer_context,
        viewer_capabilities,
        viewer_handoff_context,
    )

    lifecycle.meta["viewer_context"] = build_viewer_context(
        root=get_project().build_root,
        label=label,
        kind="version",
        version=version_num,
        models={
            "a": {"version": prev["version"], "label": prev["label"]} if prev_glb else {
                "version": version_num, "label": label,
            },
            **({"b": {"version": version_num, "label": label}} if prev_glb else {}),
        },
        ensure_live_url=bool(open_view and glb_ok),
    )
    viewer_path = version_dir / "viewer.html"
    viewer_ok = False
    if glb_ok:
        def _write_viewer():
            def _render():
                _render_unified(
                    viewer_path,
                    prev_glb or glb_path,
                    glb_path if prev_glb else None,
                    label_a=prev["label"] if prev_glb else label,
                    label_b=label if prev_glb else None,
                    default_mode="side-by-side" if prev_glb else "single-a",
                    preview_png=preview_path if preview_ok else None,
                    diff_side_png=(
                        version_dir / "diff_side.png"
                        if diff_meta and diff_meta.get("side_by_side")
                        else None
                    ),
                    diff_overlay_png=(
                        version_dir / "diff_overlay.png"
                        if diff_meta and diff_meta.get("overlay")
                        else None
                    ),
                    diff_volume_png=(
                        version_dir / "diff_volume.png"
                        if diff_meta and diff_meta.get("volume_png")
                        else None
                    ),
                    viewer_context=lifecycle.meta["viewer_context"],
                )

            if comparison_recorder is not None:
                with comparison_recorder.observe("viewer_generation"):
                    _render()
            else:
                _render()

        viewer_ok, _ = _attempt_artifact("viewer", _write_viewer)
        if viewer_ok:
            lifecycle.meta["viewer"] = f"{dir_name}/viewer.html"
            lifecycle.persist()
    else:
        lifecycle.set_artifact(
            "viewer",
            "skipped",
            message="Viewer GLB was unavailable.",
        )

    project_viewer = None
    if viewer_ok:
        from agentcad.project_viewer import handoff
        project_viewer = handoff(get_project().build_root, version_dir, open_view=open_view)
    viewer_opened = bool(project_viewer and project_viewer.get("opened"))
    if open_view and viewer_ok:
        try:
            reused = bool(project_viewer and project_viewer.get("reused"))
            lifecycle.set_artifact(
                "browser",
                "success" if viewer_opened or reused else "unavailable",
                message=None if viewer_opened or reused else (
                    (project_viewer or {}).get("message", "Browser did not open.")
                ),
            )
        except Exception as exc:
            # Browser launch is best-effort and must not discard a valid import.
            viewer_opened = False
            lifecycle.set_artifact(
                "browser", "failed", message=f"{type(exc).__name__}: {exc}"
            )
    elif open_view:
        lifecycle.set_artifact(
            "browser", "skipped", message="Viewer artifact was unavailable."
        )

    lifecycle.finish_pending(message="Optional artifact was not needed.")

    # 11. Output JSON. Mirrors committed metadata plus next_actions per the
    #     `next_actions` design convention.
    response = lifecycle.response()
    if show_report and inspection_payload is not None:
        response["inspection"] = inspection_payload
    step_argument = shlex.quote(get_project().response_path(version_dir / "output.step"))
    root_arg = " --build-dir " + shlex.quote(str(get_project().build_root)) if get_project().configured else ""
    response["viewer_opened"] = viewer_opened
    if project_viewer:
        response["project_viewer"] = project_viewer
        response["viewer_capabilities"] = viewer_capabilities(
            project_viewer,
            has_b=bool(prev_glb),
            has_agent_view=bool(preview_ok or diff_meta),
        )
        response["context"] = viewer_handoff_context(
            get_project(),
            version=version_num,
            label=label,
            source=get_project().response_path(version_dir / "output.step"),
        )
        if project_viewer.get("url"):
            response["hint"] = f"Live project: {project_viewer['url']} — updates automatically. Version snapshot: {response['viewer']}."
    if scaffold_written:
        response["scaffold"] = "edit.py"
    response["next_actions"] = [
        f"agentcad docs editing{root_arg} — read the imported-Part contract, then modify and run edit.py",
        f"agentcad measure {step_argument}{root_arg} — check dimensions before editing",
    ] if scaffold_written else [
        f"agentcad viewer open{root_arg} — open or reuse the canonical live viewer with comments",
        f"agentcad measure {step_argument}{root_arg} — check dimensions before editing",
    ]
    if manifest_ok:
        sample = response["geometry_manifest"]["sample_ids"]["face"]
        if sample:
            response["next_actions"][-1] = (
                f"agentcad inspect {step_argument} --id {sample} --image{root_arg}"
                " — highlight this ID; add --isolate to show only the target"
            )
    response["more_at"] = "agentcad docs editing"
    click.echo(json.dumps(response))

    if not click.get_current_context().meta.get("import_request"):
        maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)


# --- helpers ----------------------------------------------------------------

def _emit(payload: dict, exit_code: int = 0) -> None:
    click.get_current_context().meta["import_exit_code"] = exit_code
    click.echo(json.dumps(payload))
    if exit_code != 0:
        sys.exit(exit_code)


def _edit_scaffold(
    version_dir: str,
    original_filename: str,
    label: str,
    runtime: str,
    build_dir: str | None = None,
    geometry_manifest: bool = False,
) -> str:
    """Templated edit.py — gives the agent a working starting point.

    Build123d projects get the M60 edit helpers (`load_step`,
    `fillet_edges`, etc.). Cadquery projects get the documented
    kernel-neutral path (`importers.importStep` + native selectors)
    since the M60 helpers fail-fast under cq.
    """
    if runtime == "cadquery":
        source = _edit_scaffold_cadquery(version_dir, original_filename, label)
    else:
        source = _edit_scaffold_build123d(version_dir, original_filename, label)
        if geometry_manifest:
            version_token = Path(version_dir).name.split("_", 1)[0]
            source = source.replace(
                "from build123d import *",
                "from build123d import *\nfrom agentcad.geometry_manifest import load_geometry",
            ).replace(
                "# load_step() returns the imported baseline as a build123d Part.",
                "# geometry.shape returns the checked imported baseline as a build123d Part.",
            ).replace(
                "base = load_step(" + json.dumps(version_dir + '/output.step') + ")",
                "geometry = load_geometry(" + json.dumps(version_dir + '/output.step') + ")\nbase = geometry.shape",
            ).replace(
                "# --- Edit here",
                "# Typed IDs are bound to this baseline's geometry_manifest.json.\n"
                "# Inspect IDs, images and code selectors refer to this saved baseline.\n"
                "# Look up one record: agentcad inspect " + shlex.quote(version_dir + '/output.step') + f" --id face_{version_token}_1\n"
                "# Select it with geometry.pick_face('face_v...') or geometry.pick_edge('edge_v...').\n"
                "# Selectors address the original baseline; inspect each newly saved version.\n\n"
                "# --- Edit here",
            )
    if build_dir is not None:
        source = source.replace(
            "agentcad run edit.py --label my_edit",
            "agentcad run edit.py --label my_edit --build-dir " + shlex.quote(build_dir),
        )
    return source


def _edit_scaffold_build123d(version_dir: str, original_filename: str, label: str) -> str:
    return f'''"""Edit script for `{label}` (imported from `{original_filename}`).

Modify the imported part below, then run:

    agentcad run edit.py --label my_edit

Each run produces a new version that auto-diffs against the most recent
prior version (the imported baseline on first run; your previous edit
on subsequent runs). Use `agentcad diff {label} my_edit` for an explicit
comparison against the import.
"""
from build123d import *


# load_step() returns the imported baseline as a build123d Part.
# Part topology collections are methods: base.solids(), base.faces(), base.edges().
# Use base.bounding_box() when the edit itself needs the bounds; for read-only
# dimensions and feature discovery, prefer `agentcad measure` / `agentcad inspect`.
base = load_step({json.dumps(version_dir + '/output.step')})


# --- Edit here ---------------------------------------------------------------
# Examples (delete or replace as needed):
#
#   target features by ID — run `agentcad inspect <step> --ids` to see them:
#     result = fillet_edges(base, [4, 6, 8, 9], 0.5)   # IDs from inspect output
#     result = chamfer_edges(base, 4, 1.0)             # single ID also works
#     result = shell_faces(base, top_face_id, -1.5)    # negative = inward wall
#
#   or use build123d operators directly:
#     result = base + Box(10, 10, 5).move(Location((25, 0, 0)))   # union
#     result = base - Cylinder(radius=2.5, height=20)             # cut
#
result = base


show_object(result)
'''


def _edit_scaffold_cadquery(version_dir: str, original_filename: str, label: str) -> str:
    """Cadquery scaffold — uses the kernel-neutral fallback documented in
    `agentcad docs editing`. The M60 edit helpers (`load_step`,
    `fillet_edges`, `pick_face`, `pick_edge`) are build123d-only and
    fail validation under cq, so cq scripts go through
    `cadquery.importers.importStep` and use native selectors.
    """
    return f'''"""Edit script for `{label}` (imported from `{original_filename}`).

Modify the imported part below, then run:

    agentcad run edit.py --label my_edit

Each run produces a new version that auto-diffs against the most recent
prior version. Use `agentcad diff {label} my_edit` for an explicit
comparison against the import.
"""
import cadquery as cq
from cadquery import importers


# Load the imported baseline as a cadquery Workplane.
base = importers.importStep({json.dumps(version_dir + '/output.step')})


# --- Edit here ---------------------------------------------------------------
# Examples (delete or replace as needed):
#
#   filter edges by position, then fillet/chamfer:
#     bottom_rim = [
#         e for e in base.edges().vals()
#         if abs(e.BoundingBox().zmin) < 1e-3 and abs(e.BoundingBox().zmax) < 1e-3
#     ]
#     solid = base.val()
#     result = cq.Workplane("XY").add(solid.fillet(0.5, bottom_rim))
#
#   or use cadquery operators directly:
#     result = base.union(cq.Workplane("XY").box(10, 10, 5).translate((25, 0, 2.5)))
#     result = base.cut(cq.Workplane("XY").circle(2.5).extrude(20))
#
result = base


show_object(result)
'''


def _safe_label(s: str) -> str:
    """Sanitize a label for use as a directory name. Keeps alphanumerics,
    hyphens, and underscores; replaces everything else with underscores."""
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in s)
    return safe or "import"


def _find_prev_success(versions):
    for v in reversed(versions):
        if v.get("status") == "success":
            return v
    return None


def _export_step(topo_shape, output_path: Path) -> None:
    """Preserve assembly documents; wrap raw shapes in the legacy compound."""
    from agentcad.step_assembly import StepAssembly, write_step_assembly
    if isinstance(topo_shape, StepAssembly):
        write_step_assembly(topo_shape, output_path)
        return

    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    from agentcad.step_io import write_step_shape

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, topo_shape)
    write_step_shape(compound, output_path)


# --- non-Tier-0 polite-no responses ----------------------------------------
# These mirror the responses in `inspect_cmd._inspect_*` branches but adapt
# the messaging to the import context ("can't import" vs "can't edit").

def _emit_non_tier0(file: str, detection: dict) -> None:
    category = detection["category"]

    if category == file_detect.MISSING:
        _emit({
            "command": "import", "status": "error",
            "format_detected": None,
            "message": f"File '{file}' not found.",
            "suggestion": (
                "Check the path — the file does not exist at this location. "
                "If you expected it from a download, verify the source returned the file."
            ),
        }, exit_code=1)
        return

    if category == file_detect.NOT_A_FILE:
        reason = detection.get("reason", "not_a_regular_file")
        _emit({
            "command": "import", "status": "error",
            "format_detected": None,
            "message": f"Path '{file}' is not a regular file ({reason}).",
            "suggestion": "Pass a path to a real CAD file.",
        }, exit_code=1)
        return

    if category == file_detect.EMPTY:
        _emit({
            "command": "import", "status": "empty",
            "format_detected": detection.get("format"),
            "extension": detection.get("extension"),
            "size_bytes": 0,
            "message": f"File '{file}' is empty.",
            "suggestion": "Re-export from your CAD tool; the file may be a failed write.",
        }, exit_code=1)
        return

    if category == file_detect.MALFORMED:
        expected = detection.get("expected_format")
        actual = detection.get("format")
        if actual == "html":
            message = (
                f"Extension is .{expected} but content is HTML — likely a failed "
                "download (error page saved instead of the file)."
            )
            suggestion = (
                "Re-download the file; verify the source URL returns the CAD file, not HTML."
            )
        else:
            message = (
                f"Extension claims '{expected}' but content looks like '{actual}'. "
                "File appears mislabeled or corrupted."
            )
            suggestion = (
                f"Re-export as {expected} from your CAD tool, or rename to match the real format."
            )
        _emit({
            "command": "import", "status": "malformed",
            "format_detected": actual,
            "expected_format": expected,
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": message,
            "suggestion": suggestion,
        }, exit_code=1)
        return

    if category == file_detect.UNKNOWN_FORMAT:
        _emit({
            "command": "import", "status": "unknown_format",
            "format_detected": detection.get("format"),
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"agentcad doesn't recognize extension '{detection.get('extension')}' "
                "for import."
            ),
            "suggestion": (
                "agentcad imports STEP / STP / BREP files. "
                "If this is a CAD file, re-export as STEP."
            ),
        }, exit_code=1)
        return

    if category == file_detect.DISPLAY_FORMAT:
        fmt = detection["format"]
        _emit({
            "command": "import", "status": "display_format",
            "format_detected": fmt,
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"{fmt.upper()} is an export/display format, not a CAD source file. "
                "agentcad's edit pipeline operates on B-rep (STEP/BREP)."
            ),
            "suggestion": (
                "Ask the original tool to export STEP — agentcad imports STEP losslessly."
            ),
        }, exit_code=1)
        return

    if category == file_detect.TIER2_RECOGNIZED:
        fmt = detection["format"]
        _emit({
            "command": "import", "status": "recognized_deferred",
            "format_detected": fmt,
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"Format '{fmt}' is recognized but not in agentcad's v0 import scope."
            ),
            "suggestion": (
                "Convert to STEP (lossless for B-rep formats) or run "
                "`agentcad feedback` if support would unblock you."
            ),
        }, exit_code=1)
        return

    if category == file_detect.TIER1_MESH:
        _emit({
            "command": "import", "status": "limited",
            "format_detected": detection["format"],
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "editable": False,
            "message": (
                "Can't import an STL — agentcad's edit pipeline is B-rep only. "
                "STL files describe shapes as triangle meshes, which can't be "
                "filleted, shelled, or have faces selected."
            ),
            "suggestion": (
                "Recreate the part parametrically (run `agentcad docs patterns` "
                "for examples), or ask the original tool to export STEP."
            ),
        }, exit_code=1)
        return

    # Fallback — should never happen if file_detect categories stay in sync.
    _emit({
        "command": "import", "status": "error",
        "format_detected": detection.get("format"),
        "message": f"Unhandled file category '{category}'.",
    }, exit_code=1)
