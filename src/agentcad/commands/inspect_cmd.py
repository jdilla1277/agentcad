import json
import math
import shlex
import signal
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import click
from agentcad.project import get_project, project_options

from agentcad import file_detect
from agentcad.commands._daemon_routing import (
    maybe_route_through_daemon,
    maybe_spawn_daemon_for_next_run,
)
from agentcad.native_io import suppress_native_output
from agentcad.inspection_delivery import delivery_options, forward_options, read_snapshot
from agentcad.experimental_inspect import option as inspect_option, enabled as inspect_enabled
from agentcad.experimental_geometry_search import option as search_option

DEFAULT_ID_LIMIT = 100
DEFAULT_VALIDATION_TIMEOUT_S = 90.0
VALIDATION_TIMEOUT_ENV = "AGENTCAD_INSPECT_TIMEOUT_S"
LARGE_FILE_PROGRESS_BYTES = 5_000_000
VALIDATION_PHASES = (
    "native_load",
    "structural_validation",
    "topology_extraction",
    "feature_extraction",
)


class _InspectValidationTimeout(BaseException):
    """Keep the inspect budget outside broad native-parser catches."""


class _ValidationPhaseTracker:
    def __init__(self, budget_s: float | None, *, progress: bool):
        self.budget_s = budget_s
        self.progress = progress
        self.started_at = time.perf_counter()
        self.active_phase = None
        self.active_started_at = None
        self.entries = {
            name: {"status": "pending"} for name in VALIDATION_PHASES
        }

    @contextmanager
    def observe(self, phase: str):
        self.active_phase = phase
        self.active_started_at = time.perf_counter()
        if self.progress:
            click.echo(
                f"[agentcad] inspect phase: {phase.replace('_', ' ')}…",
                err=True,
            )
        try:
            yield
        except Exception as exc:
            self.entries[phase] = {
                "status": "failed",
                "duration_ms": self._active_duration_ms(),
                "message": f"{type(exc).__name__}: {exc}",
            }
            self._clear_active()
            raise
        else:
            duration_ms = self._active_duration_ms()
            if self.expired:
                self.mark_timeout(phase, duration_ms=duration_ms)
                raise _InspectValidationTimeout()
            self.entries[phase] = {
                "status": "success",
                "duration_ms": duration_ms,
            }
            self._clear_active()

    @property
    def expired(self) -> bool:
        return (
            self.budget_s is not None
            and time.perf_counter() - self.started_at >= self.budget_s
        )

    @property
    def elapsed_s(self) -> float:
        return round(time.perf_counter() - self.started_at, 6)

    def skip(self, phase: str, message: str) -> None:
        self.entries[phase] = {"status": "skipped", "message": message}

    def mark_timeout(
        self,
        phase: str | None = None,
        *,
        duration_ms: float | None = None,
    ) -> str:
        phase = phase or self.active_phase
        if phase is None:
            phase = next(
                (
                    name
                    for name, entry in self.entries.items()
                    if entry.get("status") == "pending"
                ),
                None,
            )
        if phase is None:
            phase = next(
                (
                    name
                    for name in reversed(VALIDATION_PHASES)
                    if self.entries[name].get("status") == "success"
                ),
                "native_load",
            )
        if phase in self.entries:
            self.entries[phase] = {
                "status": "timeout",
                "duration_ms": (
                    self._active_duration_ms()
                    if duration_ms is None
                    else duration_ms
                ),
            }
        for name, entry in self.entries.items():
            if entry.get("status") == "pending":
                self.skip(name, f"Not reached after {phase} timed out.")
        self._clear_active()
        return phase

    def _active_duration_ms(self) -> float:
        if self.active_started_at is None:
            return 0
        return round(
            (time.perf_counter() - self.active_started_at) * 1000,
            3,
        )

    def _clear_active(self) -> None:
        self.active_phase = None
        self.active_started_at = None


def _install_validation_timeout(tracker: _ValidationPhaseTracker):
    if tracker.budget_s is None:
        return None
    if threading.current_thread() is not threading.main_thread():
        return None
    if (
        not hasattr(signal, "SIGALRM")
        or not hasattr(signal, "setitimer")
        or not hasattr(signal, "getitimer")
    ):
        return None

    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    if 0 < previous_timer[0] <= tracker.budget_s:
        # A host-level deadline (for example pytest-timeout) is already
        # stricter. Do not mask or postpone it.
        return None

    def _handle_timeout(_signum, _frame):
        tracker.mark_timeout()
        raise _InspectValidationTimeout()

    signal.signal(signal.SIGALRM, _handle_timeout)
    signal.setitimer(signal.ITIMER_REAL, tracker.budget_s)
    return previous_handler, previous_timer, time.perf_counter()


def _clear_validation_timeout(previous_state) -> None:
    if previous_state is None:
        return
    previous_handler, previous_timer, installed_at = previous_state
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous_handler)
    if previous_timer[0] > 0:
        elapsed = time.perf_counter() - installed_at
        remaining = max(previous_timer[0] - elapsed, 0.000001)
        signal.setitimer(
            signal.ITIMER_REAL,
            remaining,
            previous_timer[1],
        )


@click.command("inspect")
@click.argument("file")
@click.option("--query", default=None, help='WIP exact search JSON, e.g. {"kind":"face","where":{"surface_type":"plane"}}. Requires --experimental-geometry-search; see docs inspect.')
@click.option("--search-snapshot", default=None, help="Retrieve the first page of a retained exact search; requires the geometry-search flag.")
@click.option("--cursor", default=None, help="Continue a retained exact search using its returned cursor; no CAD work.")
@click.option("--search-id", default=None, help="Retrieve one matching ID from --search-snapshot; never rerun filters.")
@click.option("--page-size", type=click.IntRange(min=1, max=100), default=10, show_default=True, help="Maximum search records per page; text budgets may return fewer with a continuation.")
@click.option("--search-images", type=click.IntRange(min=0, max=10), default=10, show_default=True, help="Maximum first-page search images. Use 0 for image-free exact filtering.")
@click.option("--id", "entity_id", help="Retrieve one typed ID from an imported or run-generated baseline's saved geometry manifest.")
@click.option("--image", "with_image", is_flag=True, help="Return a labeled 1024-square four-view sheet of a saved baseline or --id target.")
@click.option("--isolate", is_flag=True, help="Show only the --id target; requires --image. Default images highlight it in context.")
@click.option("--report", "with_report", is_flag=True, help="Prepare or reuse a compact report and ranked sample image bundle for an imported or run-generated baseline.")
@click.option("--no-images", is_flag=True, help="Omit image preparation/delivery for --report; keep the same analysis and sample plan.")
@click.option("--max-images", type=click.IntRange(min=0, max=9), default=9, show_default=True, help="Maximum distinct --report images; overall first, then alternating part/face-edge samples.")
@click.option("--text-budget", type=click.IntRange(min=1), default=2000, show_default=True, help="Estimated text-token allowance for --report (compact JSON UTF-8 bytes / 3).")
@click.option("--background", is_flag=True, help="Start --report analysis in a detached local worker and return its job.")
@click.option("--wait-timeout", type=click.FloatRange(min=0), default=None, help="Stop waiting for --report after these seconds; its worker continues.")
@click.option("--job", "job_id", default=None, help="Retrieve/control the durable inspection job for this FILE; requires --report.")
@click.option("--job-action", type=click.Choice(["status", "wait", "resume", "cancel"]), default=None, help="Action on --job. Default: wait. Cancellation stops between stages.")
@click.option("--response-snapshot", default=None, help="Retrieve a complete saved response by its delivery ID; requires --report. No CAD work.")
@click.option("--artifact", default=None, help="Read saved bytes: manifest, baseline, or a returned inventory/image path. Bounded base64 chunks; no CAD work.")
@click.option("--artifact-offset", type=click.IntRange(min=0), default=0, help="Byte offset for --artifact; continuations require --artifact-sha256.")
@click.option("--artifact-bytes", type=click.IntRange(min=1, max=49152), default=3072, show_default=True, help="Maximum raw bytes returned by --artifact (before base64 encoding).")
@click.option("--artifact-sha256", default=None, help="Require these exact artifact bytes; copy the first chunk's SHA-256 on continuation.")
@click.option("--artifact-expires-at", default=None, help="Pin the first chunk's retained-artifact expiry; copy the generated continuation action.")
@click.option(
    "--ids", "with_ids", is_flag=True,
    help="Include per-feature ID lists (solids, faces, edges) for use with "
         "pick_face / pick_edge in edit scripts. IDs are 1-indexed and "
         "stable within a shape but not across edits.",
)
@click.option(
    "--summary", "with_summary", is_flag=True,
    help="Cluster faces and edges into semantic groups (planar by axis, "
         "cylindrical by axis+radius, edges by curve type). Compact "
         "alternative to --ids for parts where the per-feature payload "
         "would blow the context budget. Combine with --ids for both.",
)
@click.option(
    "--limit",
    "id_limit",
    type=click.IntRange(min=1),
    default=DEFAULT_ID_LIMIT,
    show_default=True,
    help="Maximum records per --ids list, and maximum IDs per summary cluster.",
)
@click.option(
    "--no-limit",
    is_flag=True,
    help="Return complete --ids and summary ID lists. Can be very large.",
)
@click.option(
    "--validate-only",
    is_flag=True,
    help="Load CAD and run structural validity checks without deep topology extraction.",
)
@click.option(
    "--validation-timeout",
    type=click.FloatRange(min=0),
    default=DEFAULT_VALIDATION_TIMEOUT_S,
    envvar=VALIDATION_TIMEOUT_ENV,
    show_envvar=True,
    show_default=True,
    help="Validation budget in seconds; 0 disables the timeout.",
)
@click.option(
    "--validation-profile",
    type=click.Choice(["deliverable", "kernel"]),
    default="deliverable",
    show_default=True,
    help=(
        "Which layers decide is_valid. 'deliverable' requires the kernel check, "
        "closed shells, and a manifold mesh; 'kernel' reports the kernel check alone."
    ),
)
@click.option(
    "--cavity",
    "with_cavity",
    is_flag=True,
    default=False,
    help=(
        "Measure saved-geometry cavity/hollowness facts (internal void shells, "
        "underside closure, center headroom, wall thicknesses) directly from B-rep."
    ),
)
@click.option("--no-daemon", is_flag=True, default=False, help="Skip daemon routing for this run, even if a daemon is running. Useful for debugging.")
@inspect_option
@search_option
@project_options
@delivery_options
def inspect_cmd(
    file,
    query,
    search_snapshot,
    cursor,
    search_id,
    page_size,
    search_images,
    entity_id,
    with_image,
    isolate,
    with_report,
    no_images,
    max_images,
    text_budget,
    background,
    wait_timeout,
    job_id,
    job_action,
    response_snapshot,
    artifact,
    artifact_offset,
    artifact_bytes,
    artifact_sha256,
    artifact_expires_at,
    with_ids,
    with_summary,
    id_limit,
    no_limit,
    validate_only,
    validation_timeout,
    validation_profile,
    with_cavity,
    no_daemon,
):
    """Inspect any file. STEP/BREP get a full topology report; other formats
    get a structured 'recognized but not editable here' response. Never throws.

    Typed --id, --image, --report, --artifact and inspection job controls are
    available without opt-in. IDs and images refer to the same saved baseline.
    A saved show_regions() map (vN_LABEL/regions/<map>.json) takes --id
    region_vN_<map>_I, --image, --limit and --no-limit; see `docs inspect`.
    """
    from agentcad.experimental_geometry_search import requested as search_requested
    search_controls = dict(query=query, search_snapshot=search_snapshot, cursor=cursor,
                           search_id=search_id, page_size=page_size, search_images=search_images)
    if search_requested(search_controls):
        if (entity_id or with_image or with_report or with_ids or with_summary or with_cavity or validate_only or isolate
                or background or wait_timeout is not None or job_id or job_action or response_snapshot
                or artifact is not None or artifact_offset or artifact_bytes != 3072 or artifact_sha256
                or artifact_expires_at or max_images != 9 or no_limit or id_limit != DEFAULT_ID_LIMIT):
            raise click.UsageError("Search cannot combine with ID/report/image/job/artifact/legacy controls; use --search-images or --no-images.")
        if validation_timeout != DEFAULT_VALIDATION_TIMEOUT_S or validation_profile != "deliverable":
            raise click.UsageError("Search uses a saved baseline, not validation controls; omit --validation-timeout/--validation-profile.")
        from agentcad.geometry_search import search
        ctx = click.get_current_context()
        try:
            payload = search(file, query=query, snapshot_id=search_snapshot, cursor=cursor, object_id=search_id,
                             page_size=page_size, images=0 if no_images else search_images, text_budget=text_budget,
                             policy=ctx.meta.get("geometry_search_policy"),
                             full_response=ctx.meta.get("geometry_search_full_response", False))
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            from agentcad.geometry_search import _action
            restart_query = getattr(exc, "query", None)
            recovery = ({"restart": _action(Path(file).resolve(), query=restart_query), "restart_creates_new_evidence": True}
                        if restart_query is not None else {"restart_requires_original_query": True})
            _emit({"command": "inspect", "operation": "geometry_search", "status": "error", **recovery,
                   "reason": getattr(exc, "reason", "geometry_search_unavailable"), "message": str(exc),
                   "experimental_geometry_search": {"enabled": True, "status": "work_in_progress"},
                   "suggestion": "Use the original baseline/build root. Rerun the original --query with the geometry-search flag for new evidence; retained pages are never regenerated."}, exit_code=1)
            return
        _emit(payload)
        return
    if artifact is None and (artifact_offset or artifact_bytes != 3072 or artifact_sha256 is not None or artifact_expires_at is not None):
        raise click.UsageError("--artifact-offset, --artifact-bytes, --artifact-sha256 and --artifact-expires-at require --artifact.")
    if artifact is not None:
        if (entity_id or with_image or with_report or with_ids or with_summary or with_cavity or validate_only
                or isolate or background or wait_timeout is not None or job_id or job_action or response_snapshot
                or no_images or max_images != 9 or text_budget != 2000 or no_limit or id_limit != DEFAULT_ID_LIMIT):
            raise click.UsageError("--artifact reads saved bytes; omit geometry, report, image and job controls.")
        from agentcad.inspection_artifacts import read_artifact
        from agentcad.project import derived_dir

        try:
            payload = read_artifact(file, artifact, derived_dir("inspect", Path(file), create=False),
                                    offset=artifact_offset, length=artifact_bytes, expected_sha256=artifact_sha256,
                                    expected_expires_at=artifact_expires_at)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            _emit({"command": "inspect", "status": "error",
                   "reason": getattr(exc, "reason", "inspection_artifact_unavailable"), "message": str(exc),
                   "suggestion": "Use the original baseline/build root and exact reference. Request a fresh report or image for new evidence; old artifact bytes are never regenerated by retrieval."}, exit_code=1)
            return
        _emit(payload)
        return
    from agentcad.region_inventory import looks_like_region_map
    if looks_like_region_map(file):
        _inspect_region_map(
            file, entity_id=entity_id, with_image=with_image,
            limit=None if id_limit == DEFAULT_ID_LIMIT else id_limit, no_limit=no_limit,
            other_options=[
                flag for flag, used in (
                    ("--isolate", isolate), ("--report", with_report), ("--ids", with_ids),
                    ("--summary", with_summary), ("--cavity", with_cavity), ("--validate-only", validate_only),
                    ("--no-images", no_images), ("--background", background),
                    ("--job", job_id), ("--response-snapshot", response_snapshot),
                ) if used
            ],
        )
        return
    if validate_only and (with_ids or with_summary or with_cavity):
        raise click.UsageError(
            "--validate-only cannot be combined with --ids, --summary, or --cavity; "
            "remove --validate-only to request deep feature or cavity extraction."
        )
    if (entity_id or with_image) and (with_ids or with_summary or validate_only or with_cavity):
        raise click.UsageError("--id/--image cannot be combined with --ids, --summary, --cavity, or --validate-only.")
    if isolate and not (entity_id and with_image):
        raise click.UsageError("--isolate requires --id and --image.")
    if with_report and (entity_id or with_image or with_ids or with_summary or validate_only or isolate or with_cavity):
        raise click.UsageError("--report cannot be combined with --id, --image, --ids, --summary, --cavity, or --validate-only.")
    if not with_report and (no_images or max_images != 9 or text_budget != 2000):
        raise click.UsageError("--no-images, --max-images and --text-budget require --report.")
    if not with_report and (background or wait_timeout is not None or job_id or job_action):
        raise click.UsageError("Inspection job controls require --report.")
    if wait_timeout is not None and not math.isfinite(wait_timeout):
        raise click.BadParameter("Use a finite number of seconds.", param_hint="--wait-timeout")
    if job_action and not job_id:
        raise click.UsageError("--job-action requires --job.")
    if job_id and (no_images or max_images != 9):
        raise click.UsageError("--job uses its saved image configuration; omit --no-images/--max-images.")
    if background and (job_action in {"status", "wait", "cancel"} or wait_timeout is not None):
        raise click.UsageError("--background cannot be combined with a wait deadline or status/wait/cancel action.")
    if job_id and job_action is None:
        job_action = "wait"
    if background and job_action == "wait":
        raise click.UsageError("Use --job-action resume with --background to start a saved job.")
    if response_snapshot:
        if not with_report or job_id or background or wait_timeout is not None or no_images or max_images != 9 or text_budget != 2000:
            raise click.UsageError("--response-snapshot requires --report and uses saved content; omit job/report preparation controls. Use --response-text-budget for a new delivery limit.")
        try:
            snapshot, exit_code = read_snapshot(response_snapshot, file, get_project())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            baseline = Path(file).resolve()
            mode = ["--report"] if baseline.with_name("geometry_manifest.json").is_file() else ["--validate-only"]
            _emit({"command": "inspect", "status": "error", "reason": getattr(exc, "reason", "response_snapshot_unavailable"),
                   "message": str(exc), "suggestion": "Request fresh inspection evidence, or restore the original snapshot from backup. A fresh report does not recover the historical response.",
                   "next_actions": [shlex.join(["agentcad", "inspect", str(baseline), *mode, "--build-dir", str(get_project().build_root)])]}, exit_code=1)
            return
        _emit(snapshot, exit_code=exit_code)
        return
    # Try routing through daemon. Exits before returning if reachable.
    argv = ["inspect", file]
    if with_report:
        argv.extend(["--report", "--max-images", str(max_images), "--text-budget", str(text_budget)])
        if background:
            argv.append("--background")
        if wait_timeout is not None:
            argv.extend(["--wait-timeout", str(wait_timeout)])
        if job_id:
            argv.extend(["--job", job_id, "--job-action", job_action])
    if no_images:
        argv.append("--no-images")
    if entity_id:
        argv.extend(["--id", entity_id])
    if with_image:
        argv.append("--image")
    if isolate:
        argv.append("--isolate")
    if with_ids:
        argv.append("--ids")
    if with_summary:
        argv.append("--summary")
    if with_cavity:
        argv.append("--cavity")
    if id_limit != DEFAULT_ID_LIMIT:
        argv.extend(["--limit", str(id_limit)])
    if no_limit:
        argv.append("--no-limit")
    if validate_only:
        argv.append("--validate-only")
    argv.extend(["--validation-timeout", str(validation_timeout)])
    if validation_profile != "deliverable":
        argv.extend(["--validation-profile", validation_profile])
    forward_options(argv)
    maybe_route_through_daemon(argv, no_daemon=no_daemon)

    if with_report:
        from agentcad.inspection_report import inspection_report, ReportBudgetError
        from agentcad.inspection_jobs import request_report
        from agentcad.project import derived_dir

        try:
            controlled = background or wait_timeout is not None or job_id is not None
            if not controlled:
                payload, _ = inspection_report(
                    file, derived_dir("inspect", Path(file)), images=not no_images,
                    max_images=max_images, text_budget=text_budget, response_path=get_project().response_path,
                    response_extra=get_project().describe(),
                )
            else:
                job, result, expired = request_report(
                    file, derived_dir("inspect", Path(file)), get_project(), images=not no_images,
                    max_images=max_images, text_budget=text_budget,
                    background=background, wait_timeout=wait_timeout, job_id=job_id, action=job_action,
                    response_extra=get_project().describe(),
                )
        except Exception as exc:
            _emit({"command": "inspect", "status": "error", "message": str(exc),
                   "reason": getattr(exc, "reason", "report_unavailable"),
                   "next_actions": [shlex.join(["agentcad", "inspect", str(Path(file).resolve()), "--report", "--build-dir", str(get_project().build_root)])],
                   "error_kind": "report_budget_too_small" if isinstance(exc, ReportBudgetError) else "report_unavailable"}, exit_code=1)
            return
        if not controlled:
            _emit(payload)
            return
        payload = {"command": "inspect", "status": "success" if job["status"] == "complete" else job["status"],
                   "inspection_job": job, "wait_expired": expired}
        if result:
            payload["inspection"] = result[0]
        _emit(payload, exit_code=1 if job_action not in {"status", "cancel"} and job["status"] in {"failed", "stopped", "canceled", "resource_limit"} else 0)
        return

    if entity_id or with_image:
        from agentcad.geometry_manifest import read_manifest, record, summary
        try:
            saved = read_manifest(file)
            selected = record(saved, entity_id) if entity_id else None
        except ValueError as exc:
            _emit({"command": "inspect", "status": "error", "message": str(exc)}, exit_code=1)
            return
        from agentcad.canonical_viewer import resolve_recorded_version_assets, viewer_handoff_context

        layout = get_project()
        recorded = resolve_recorded_version_assets(layout, file)
        resolved_source = layout.response_path(Path(file))
        view_action = f"agentcad view {shlex.quote(file)}" + (f" --entity-id {shlex.quote(entity_id)}" if entity_id else "")
        if layout.configured:
            view_action += " --build-dir " + shlex.quote(str(layout.build_root))
        payload = {
            "command": "inspect", "status": "success",
            "geometry_manifest": summary(file, saved), "entity": selected,
            "selector": {
                "backend": "build123d",
                "call": f"geometry.pick_{selected['kind']}({entity_id!r})",
            } if selected and selected["kind"] in ("face", "edge") and len(selected["occurrence_ids"]) <= 1 else None,
            "context": viewer_handoff_context(
                layout,
                version=recorded["version"] if recorded else None,
                label=recorded["label"] if recorded else None,
                source=resolved_source,
                selected_ids=[entity_id] if entity_id else None,
            ),
            "viewer_handoff": {
                "command": view_action,
                "mcp": {
                    "tool": "view",
                    "arguments": {
                        "file": resolved_source,
                        "cwd": str(layout.project_root),
                        **({"config": {"handoff": {"selected_entity_ids": [entity_id]}}} if entity_id else {}),
                        **({"build_dir": str(layout.build_root)} if layout.configured else {}),
                    },
                },
            },
            "next_actions": ["agentcad docs editing — load this baseline with load_geometry; part/occurrence records link to their members"],
        }
        image_action = f"agentcad inspect {shlex.quote(file)}" + (f" --id {entity_id}" if entity_id else "") + " --image"
        if get_project().configured:
            image_action += " --build-dir " + shlex.quote(str(get_project().build_root))
        payload["next_actions"].insert(0, image_action)
        if with_image:
            from agentcad.geometry_images import geometry_image
            from agentcad.project import derived_dir
            try:
                image = geometry_image(file, derived_dir("inspect", Path(file)), object_id=entity_id, isolate=isolate)
                for key in ("png", "metadata"):
                    image[key] = get_project().response_path(Path(image[key]))
                payload["image"] = {"status": "success", **image}
                if entity_id and not isolate:
                    payload["next_actions"][0] = image_action + " --isolate"
                elif not entity_id and payload["geometry_manifest"]["sample_ids"]["face"]:
                    sample = payload["geometry_manifest"]["sample_ids"]["face"]
                    payload["next_actions"][0] = f"agentcad inspect {shlex.quote(file)} --id {sample} --image"
            except Exception as exc:
                payload.update(status="error", error_kind="image_unavailable")
                if hasattr(exc, "reason"):
                    payload["reason"] = exc.reason
                payload["image"] = {"status": "failed", "message": str(exc)}
                payload["next_actions"] = [
                    image_action + (" --isolate" if isolate else ""),
                    f"agentcad inspect {shlex.quote(file)}" + (f" --id {entity_id}" if entity_id else " --ids"),
                ]
                payload["suggestion"] = (
                    "Resolve the reported image error and retry, or inspect the record without --image. "
                    "Headless Linux PNG rendering requires X11/GLX, for example xvfb-run -a."
                )
                if getattr(exc, "reason", None) == "inspection_cache_resource_limit":
                    payload["suggestion"] = "Increase inspection.cache.max_bytes in agentcad.toml and retry the same image request. The geometry record is available without --image."
                _emit(payload, exit_code=1)
                return
        _emit(payload)
        return

    file_path = Path(file)
    detection = file_detect.detect_file_type(file_path)
    category = detection["category"]

    if category == file_detect.MISSING:
        _emit({
            "command": "inspect", "status": "error",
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
            "command": "inspect", "status": "error",
            "format_detected": None,
            "message": f"Path '{file}' is not a regular file ({reason}).",
            "suggestion": "Pass a path to a real CAD file.",
        }, exit_code=1)
        return

    if category == file_detect.EMPTY:
        _emit({
            "command": "inspect", "status": "empty",
            "format_detected": detection.get("format"),
            "extension": detection.get("extension"),
            "size_bytes": 0,
            "message": f"File '{file}' is empty.",
            "suggestion": "Re-export from your CAD tool; the file may be a failed write.",
        }, exit_code=1)
        return

    if category == file_detect.MALFORMED:
        _emit_malformed(file, detection)
        return

    if category == file_detect.UNKNOWN_FORMAT:
        _emit({
            "command": "inspect", "status": "unknown_format",
            "format_detected": detection.get("format"),
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"agentcad doesn't recognize extension '{detection.get('extension')}'."
            ),
            "suggestion": (
                "Supported formats: .step .stp .brep (full edit), .stl (inspect-only). "
                "If this is a CAD file, re-export as STEP."
            ),
        }, exit_code=0)
        return

    if category == file_detect.DISPLAY_FORMAT:
        fmt = detection["format"]
        _emit({
            "command": "inspect", "status": "display_format",
            "format_detected": fmt,
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"{fmt.upper()} is an export/display format, not a source CAD format."
            ),
            "suggestion": (
                "Ask the original tool to export STEP — that's the format agentcad edits."
            ),
        }, exit_code=0)
        return

    if category == file_detect.TIER2_RECOGNIZED:
        fmt = detection["format"]
        _emit({
            "command": "inspect", "status": "recognized_deferred",
            "format_detected": fmt,
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "message": (
                f"Format '{fmt}' is recognized but not in agentcad's v0 edit scope."
            ),
            "suggestion": (
                "Convert to STEP (lossless for B-rep formats) or run "
                "`agentcad feedback` if support would unblock you."
            ),
        }, exit_code=0)
        return

    if category == file_detect.TIER1_MESH:
        _emit({
            "command": "inspect", "status": "limited",
            "format_detected": detection["format"],
            "extension": detection.get("extension"),
            "size_bytes": detection.get("size_bytes"),
            "editable": False,
            "message": (
                "STL is a triangle mesh — agentcad's edit pipeline is B-rep. "
                "Faces and edges in a mesh are facets, not semantic features, so "
                "fillet, shell, and face-extrude don't apply."
            ),
            "suggestion": (
                "Recreate parametrically (run `agentcad docs patterns` for examples), "
                "or ask the original tool to export STEP."
            ),
        }, exit_code=0)
        return

    if category == file_detect.TIER0_BREP:
        _inspect_tier0(
            str(file_path.absolute()),
            detection,
            with_ids=with_ids,
            with_summary=with_summary,
            with_cavity=with_cavity,
            id_limit=None if no_limit else id_limit,
            validate_only=validate_only,
            validation_timeout=(
                None if validation_timeout == 0 else validation_timeout
            ),
            validation_profile=validation_profile,
        )
        # Fork off the warm process as the daemon — only the Tier 0 path
        # paid the OCP cost worth keeping around. Idempotent on its own.
        maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)
        return

    # Defensive: no other categories should reach here.
    _emit({
        "command": "inspect", "status": "error",
        "format_detected": None,
        "message": f"Unhandled file category '{category}'.",
    }, exit_code=1)


def _inspect_region_map(file, *, entity_id, with_image, limit, no_limit, other_options):
    """Read a saved show_regions() map: no source execution, no new version."""
    from agentcad.region_inventory import DEFAULT_LIMIT, RegionMapError, inspect_payload

    if other_options:
        raise click.UsageError(
            f"{', '.join(other_options)} do not apply to a region map; use --id, "
            "--image, --limit or --no-limit."
        )
    layout = get_project()
    try:
        payload, exit_code = inspect_payload(
            file, entity_id=entity_id, image=with_image,
            limit=limit or DEFAULT_LIMIT, no_limit=no_limit,
            response_path=layout.response_path,
            build_dir=layout.build_root if layout.configured else None,
        )
    except RegionMapError as exc:
        _emit({
            "command": "inspect", "status": "error", "reason": exc.reason,
            "message": str(exc), "suggestion": exc.suggestion,
        }, exit_code=1)
        return
    _emit(payload, exit_code=exit_code)


def _emit(payload: dict, exit_code: int = 0) -> None:
    click.get_current_context().meta["inspection_exit_code"] = exit_code
    click.echo(json.dumps(payload))
    if exit_code != 0:
        sys.exit(exit_code)


def _emit_malformed(file: str, detection: dict) -> None:
    expected = (
        detection.get("expected_format")
        or detection.get("extension")
        or "CAD"
    )
    expected_name = str(expected).upper()
    actual = detection.get("format")
    if actual == "html":
        reason = (
            f"{Path(file).name} contains HTML instead of {expected_name} CAD, "
            "likely because a download saved an error page."
        )
    else:
        reason = (
            f"{Path(file).name} claims to be {expected_name} CAD but its "
            f"content looks like {actual or 'an unknown format'}."
        )
    _emit_malformed_recovery(file, detection, reason)


def _malformed_recovery_action() -> str:
    """Return one executable route back to kernel-generated CAD."""
    for script_name in ("edit.py", "script.py"):
        if Path(script_name).is_file():
            run_action = (
                f"agentcad run {shlex.quote(script_name)} "
                "--label recovered"
            )
            if not get_project().manifest_path.is_file():
                return "agentcad init --name recovered && " + run_action
            return run_action
    return "agentcad docs quickstart"


def _emit_malformed_recovery(
    file: str,
    detection: dict,
    reason: str,
) -> None:
    """Emit one clean malformed-CAD error and one executable recovery."""
    _emit({
        "command": "inspect",
        "status": "malformed",
        "error_kind": "malformed_cad",
        "format_detected": detection.get("format"),
        "expected_format": detection.get("expected_format"),
        "extension": detection.get("extension"),
        "size_bytes": detection.get("size_bytes"),
        "message": (
            f"{reason} Do not create or repair STEP by writing or truncating "
            "text; use AgentCAD's CAD-kernel-backed run workflow or import a "
            "valid CAD export."
        ),
        "next_actions": [_malformed_recovery_action()],
    }, exit_code=1)


def _inspect_tier0(
    file_path: str,
    detection: dict,
    *,
    with_ids: bool = False,
    with_summary: bool = False,
    with_cavity: bool = False,
    id_limit: int | None = DEFAULT_ID_LIMIT,
    validate_only: bool = False,
    validation_timeout: float | None = DEFAULT_VALIDATION_TIMEOUT_S,
    validation_profile: str = "deliverable",
) -> None:
    tracker = _ValidationPhaseTracker(
        validation_timeout,
        progress=detection.get("size_bytes", 0) >= LARGE_FILE_PROGRESS_BYTES,
    )
    previous_timeout = _install_validation_timeout(tracker)
    try:
        _inspect_tier0_impl(
            file_path,
            detection,
            with_ids=with_ids,
            with_summary=with_summary,
            with_cavity=with_cavity,
            id_limit=id_limit,
            validate_only=validate_only,
            tracker=tracker,
            validation_profile=validation_profile,
        )
    except _InspectValidationTimeout:
        _emit_validation_timeout(
            file_path,
            detection,
            tracker,
            validate_only=validate_only,
        )
    finally:
        _clear_validation_timeout(previous_timeout)


def _emit_validation_timeout(
    file_path: str,
    detection: dict,
    tracker: _ValidationPhaseTracker,
    *,
    validate_only: bool,
) -> None:
    phase = next(
        (
            name
            for name, entry in tracker.entries.items()
            if entry.get("status") == "timeout"
        ),
        None,
    )
    if phase is None:
        phase = tracker.mark_timeout()
    budget_s = tracker.budget_s or 0
    retry_budget = max(180.0, budget_s * 2)
    command_path = shlex.quote(file_path)
    _emit({
        "command": "inspect",
        "status": "validation_timeout",
        "error_kind": "validation_timeout",
        "file": file_path,
        "retryable": True,
        "timed_out_phase": phase,
        "elapsed_s": tracker.elapsed_s,
        "validation_budget_s": budget_s,
        "validation_mode": (
            "structural_only" if validate_only else "deep"
        ),
        "validation_phases": tracker.entries,
        "format_detected": detection.get("format"),
        "extension": detection.get("extension"),
        "size_bytes": detection.get("size_bytes"),
        "message": (
            f"CAD validation exceeded its {budget_s:g}s budget during "
            f"{phase.replace('_', ' ')}. The file was not classified as "
            "malformed."
        ),
        "next_actions": [
            f"agentcad inspect {command_path} --validate-only "
            f"--validation-timeout {retry_budget:g}",
            f"agentcad inspect {command_path} "
            f"--validation-timeout {retry_budget:g}",
        ],
    }, exit_code=1)


def _inspect_tier0_impl(
    file_path: str,
    detection: dict,
    *,
    with_ids: bool,
    with_summary: bool,
    with_cavity: bool,
    id_limit: int | None,
    validate_only: bool,
    tracker: _ValidationPhaseTracker,
    validation_profile: str = "deliverable",
) -> None:
    """Full topology report for STEP/BREP files. OCCT failures are caught and
    surfaced as malformed — never as a stack trace, never as a leaked native
    diagnostic on stdout."""
    try:
        payload, topo_shape = _topology_report(
            file_path,
            return_shape=True,
            format_hint=detection.get("format"),
            validate_only=validate_only,
            tracker=tracker,
            validation_profile=validation_profile,
        )
    except Exception:
        _emit_malformed_recovery(
            file_path,
            detection,
            (
                f"AgentCAD's CAD kernel could not read {Path(file_path).name} "
                f"as {str(detection.get('format')).upper()} CAD."
            ),
        )
        return

    command_path = shlex.quote(file_path)
    is_versioned = _is_recorded_version_file(Path(file_path))
    payload.update({
        "format_detected": detection.get("format"),
        "extension": detection.get("extension"),
        "size_bytes": detection.get("size_bytes"),
        "validation_mode": (
            "structural_only" if validate_only else "deep"
        ),
        "validation_budget_s": tracker.budget_s or 0,
        "validation_phases": tracker.entries,
    })
    if validate_only:
        tracker.skip("feature_extraction", "Skipped by --validate-only.")
        payload["validation_phases"] = tracker.entries
        payload["next_actions"] = [
            f"agentcad inspect {command_path} "
            f"--validation-timeout {(tracker.budget_s or 0):g}"
        ]
        payload["more_at"] = "agentcad docs inspect"
        _emit(payload, exit_code=0)
        return
    if is_versioned:
        payload.update({
            "next_actions": [
                f"agentcad view {command_path} — open in a browser to inspect "
                "or share with humans",
                f"agentcad measure {command_path} — get dimensions, edge "
                "lengths, and hole diameters",
            ],
            "more_at": "agentcad docs inspect",
        })
    else:
        payload.update({
            "next_actions": [
                f"agentcad import {command_path} — adopt the existing CAD as a "
                "versioned baseline and create edit.py",
                f"agentcad inspect {command_path} --ids — get feature IDs for "
                "targeted edits",
            ],
            "more_at": "agentcad docs editing",
        })

    if with_ids or with_summary:
        with tracker.observe("feature_extraction"):
            from agentcad import topo_ids
            truncations = []
            if with_ids:
                counts = topo_ids.topology_counts(topo_shape)
                payload["solids"] = topo_ids.solid_entries(
                    topo_shape, limit=id_limit
                )
                payload["faces"] = topo_ids.face_entries(
                    topo_shape, limit=id_limit
                )
                payload["edges"] = topo_ids.edge_entries(
                    topo_shape, limit=id_limit
                )
                from OCP.TopAbs import TopAbs_VERTEX
                counts["vertices"] = topo_ids._indexed_map(topo_shape, TopAbs_VERTEX).Extent()
                payload["vertices"] = topo_ids.vertex_entries(topo_shape, limit=id_limit)
                truncations.extend(_list_truncations(
                    counts,
                    {
                        "solids": len(payload["solids"]),
                        "faces": len(payload["faces"]),
                        "edges": len(payload["edges"]),
                        "vertices": len(payload["vertices"]),
                    },
                    id_limit,
                ))
            if with_summary:
                payload["summary"] = topo_ids.summary_entries(
                    topo_shape,
                    id_limit=id_limit,
                )
                truncations.extend(
                    _summary_truncations(payload["summary"])
                )
            if truncations:
                payload["truncation"] = {
                    "limited": True,
                    "limit": id_limit,
                    "fields": truncations,
                    "recommended_commands": _recommended_limit_commands(
                        file_path,
                        with_ids=with_ids,
                        with_summary=with_summary,
                    ),
                }
            if with_ids and inspect_enabled():
                from agentcad.geometry_manifest import MANIFEST_NAME, read_manifest, summary
                if Path(file_path).with_name(MANIFEST_NAME).is_file() and Path(file_path).name == "output.step":
                    try:
                        saved = read_manifest(file_path)
                        for plural, kind in (("solids", "solid"), ("faces", "face"), ("edges", "edge")):
                            for entry in payload[plural]:
                                typed = f"{kind}_v{saved['version']}_{entry['id']}"
                                issued = saved["entities"][typed]
                                if any(issued.get(key) != value for key, value in entry.items() if key != "id"):
                                    raise ValueError("Inspection loader disagrees with the saved ID map; use --id or re-import.")
                                entry["object_id"] = typed
                        payload["geometry_manifest"] = summary(file_path, saved)
                    except (ValueError, KeyError) as exc:
                        # Do not leave a partially annotated list that suggests
                        # some selectors are safe against a mismatched baseline.
                        for plural in ("solids", "faces", "edges"):
                            for entry in payload[plural]:
                                entry.pop("object_id", None)
                        payload["geometry_manifest"] = {"status": "unavailable", "message": str(exc)}
        # When the agent has IDs (or summary IDs), the most-likely next
        # action shifts: they're here because they want to write an edit
        # script that targets specific features. Point them at the
        # import → load_step → pick_face flow.
        if is_versioned:
            payload["next_actions"] = [
                "agentcad docs editing — use the returned IDs with "
                "pick_face/pick_edge in the existing edit script",
            ]
        else:
            payload["next_actions"] = [
                f"agentcad import {command_path} — adopt the existing CAD as a "
                "versioned baseline and create edit.py",
                "agentcad docs editing — use the returned IDs with "
                "pick_face/pick_edge in edit.py",
            ]
        payload["more_at"] = "agentcad docs editing"
        saved_summary = payload.get("geometry_manifest", {})
        if saved_summary.get("manifest_id"):
            payload.setdefault("notes", []).append(
                "id is the legacy integer for pick_face/pick_edge; object_id is the typed baseline ID for geometry.pick_face/pick_edge after load_geometry."
            )
            payload["next_actions"] = [
                saved_summary["lookup_example"],
                "agentcad docs editing — use object_id strings with the baseline geometry selection context",
            ]
    else:
        tracker.skip(
            "feature_extraction",
            "Not requested; use --ids or --summary for feature details.",
        )

    # A zero-solid input cannot use the normal import/pick/edit flow, even when
    # OCCT considers its surface topology valid. Give the categorical guidance
    # precedence over edit-risk guidance, which is about difficult solids.
    if payload.get("solid_count") == 0:
        rebuild_action = (
            "follow recommended_workflow — rebuild a solid from usable profiles "
            "or faces instead of attempting normal solid edits"
            if payload.get("edit_risk") == "high"
            else "agentcad docs helpers — rebuild a solid with an extrusion, "
            "loft_sections, or another parametric construction"
        )
        payload["next_actions"] = [
            f"agentcad view {file_path} — inspect which surfaces or profiles are usable",
            rebuild_action,
        ]

    # On a high edit-risk input the generic next_actions above (view, measure,
    # or the import → pick_face flow) all assume the part is normally editable,
    # which contradicts the recommended_workflow. Make the next step coherent:
    # look, then follow the workflow — don't jump straight into an edit flow.
    elif payload.get("edit_risk") == "high":
        payload["next_actions"] = [
            f"agentcad view {file_path} — look at the geometry before deciding how to edit",
            "follow recommended_workflow — do not start with load_step() + "
            "boolean/fillet edits on this input",
        ]

    if with_cavity:
        from agentcad.section import analyze_cavity_evidence

        cavity = analyze_cavity_evidence(topo_shape)
        payload["cavity_evidence"] = cavity
        mid_x = round((cavity["measured_facts"]["bbox_mm"]["x"][0] + cavity["measured_facts"]["bbox_mm"]["x"][1]) / 2.0, 3)
        payload["next_actions"] = [
            f"agentcad render {command_path} --view iso,bottom,lower_iso --section x={mid_x:g} — render B-rep cutaway and underside evidence",
            f"agentcad view {command_path} --section x={mid_x:g} --camera lower_iso — open sliced in the canonical live 3D viewer",
            *(payload.get("next_actions") or []),
        ]

    notes = _compute_notes(payload)
    if with_ids or with_summary:
        # ID-stability caveat — load-bearing for the addressability flow.
        # Per the `notes` convention, fires whenever IDs are emitted (full
        # via --ids or per-cluster via --summary) because the same caveat
        # always applies.
        notes.append(
            "Feature IDs are 1-indexed and stable within this shape (OCP "
            "topology-traversal order) but not across edits — even a small "
            "boolean or fillet can renumber faces and edges. Re-run "
            "`inspect --ids` (or `--summary`) after each edit to get current IDs."
        )
    if notes:
        payload["notes"] = notes

    from agentcad.canonical_viewer import resolve_recorded_version_assets, viewer_handoff_context

    layout = get_project()
    recorded = resolve_recorded_version_assets(layout, file_path)
    payload["context"] = viewer_handoff_context(
        layout,
        version=recorded["version"] if recorded else None,
        label=recorded["label"] if recorded else None,
        source=layout.response_path(Path(file_path)),
    )
    payload["validation_phases"] = tracker.entries

    _emit(payload, exit_code=0)


def _is_recorded_version_file(file_path: Path) -> bool:
    """Whether ``file_path`` belongs to a version recorded by this project.

    Manifest history records a version directory rather than every artifact.
    Treating files beneath that directory as versioned covers normalized STEP
    outputs and imported source copies without depending on optional metadata.
    A missing or malformed manifest must not break ``inspect``'s never-throws
    contract, so uncertain cases remain eligible for import guidance.
    """

    manifest_path = get_project().manifest_path
    if not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text())
        if not isinstance(manifest, dict):
            return False
        target = file_path.resolve()
        for version in manifest.get("versions", []):
            if not isinstance(version, dict):
                continue
            recorded_path = version.get("path")
            if not isinstance(recorded_path, str) or not recorded_path:
                continue
            version_dir = get_project().artifact_path(recorded_path)
            if target == version_dir or version_dir in target.parents:
                return True
    except (OSError, ValueError, TypeError, RuntimeError):
        return False
    return False


def _list_truncations(
    totals: dict,
    returned: dict,
    limit: int | None,
) -> list[dict]:
    if limit is None:
        return []
    fields = []
    for name, total in totals.items():
        count = returned[name]
        if count < total:
            fields.append({
                "path": name,
                "returned": count,
                "total": total,
                "omitted": total - count,
            })
    return fields


def _summary_truncations(summary: dict) -> list[dict]:
    id_truncation = summary.get("id_truncation")
    if not id_truncation:
        return []
    fields = []
    for field in id_truncation["fields"]:
        fields.append({
            "path": f"summary.{field['path']}.ids",
            "limit_per_cluster": field["limit_per_cluster"],
            "truncated_clusters": field["truncated_clusters"],
            "omitted": field["omitted_ids"],
        })
    return fields


def _recommended_limit_commands(
    file_path: str,
    *,
    with_ids: bool,
    with_summary: bool,
) -> list[str]:
    commands = []
    if with_summary:
        commands.extend([
            f"agentcad inspect {file_path} --summary --limit 500",
            f"agentcad inspect {file_path} --summary --no-limit",
        ])
    if with_ids:
        commands.extend([
            f"agentcad inspect {file_path} --ids --limit 500",
            f"agentcad inspect {file_path} --ids --no-limit",
        ])
    if not with_summary:
        commands.insert(0, f"agentcad inspect {file_path} --summary")
    return commands


def _compute_notes(payload: dict) -> list:
    """Contextual clarifications that fire only when a combination of fields
    might confuse an agent without domain knowledge. See `notes` convention
    in `design_conventions.md`."""
    notes = []
    if payload.get("solid_count") == 0:
        from agentcad.geometry_notes import NO_SOLID_BODY_NOTE
        notes.append(NO_SOLID_BODY_NOTE)

    # is_valid==True together with free_edge_count > 0 reads as contradictory
    # to an unfamiliar agent ("the shape has dangling edges *and* the tool
    # says it's valid"). Both can be correct: is_valid checks topological
    # consistency, not closure. Free edges may appear on intentionally open
    # shells (sheet metal, surfaces) or as artifacts of boolean/fillet ops
    # on closed solids — the note covers both cases without claiming either.
    # Asymmetric face_orientations (forward vs reversed) on a valid closed
    # solid looks alarming but isn't a defect — OCCT's importer happens to
    # orient faces however it likes during STEP read, and the resulting split
    # can be wildly skewed (e.g. forward=11, reversed=107 on the Pump Manifold
    # e2e test). is_valid + free_edge_count=0 confirm the topology is sound.
    # Add a note when the asymmetry shows up so agents don't chase a non-bug.
    orientations = payload.get("face_orientations", {})
    fwd = orientations.get("forward", 0)
    rev = orientations.get("reversed", 0)
    if (
        payload.get("is_valid")
        and payload.get("free_edge_count", 0) == 0
        and fwd != rev
        and (fwd + rev) > 0
    ):
        notes.append(
            "face_orientations asymmetry (forward vs reversed counts differ) on "
            "a closed valid solid is normal — it reflects how OCCT oriented "
            "faces during import, not a defect. is_valid: true with "
            "free_edge_count: 0 confirms the topology is sound."
        )

    validation_report = payload.get("validation") or {}
    closure_status = (
        (validation_report.get("layers") or {}).get("shell_closure", {}).get("status")
    )
    if payload.get("is_valid") and payload.get("free_edge_count", 0) > 0:
        if validation_report.get("profile") == "kernel" or closure_status == "skipped":
            notes.append(
                "is_valid: true under the kernel profile means only the kernel "
                "consistency check ran; shell closure and mesh manifoldness were "
                "not checked. free_edge_count > 0 with an open shell in shells[] "
                "means this is a surface or open body, not a closed solid."
            )
        else:
            notes.append(
                "is_valid: true means every shell is closed and the surface "
                "meshes as a closed manifold, so free_edge_count > 0 here counts "
                "seam edges or shared-edge bookkeeping, not holes."
            )
    if (payload.get("solid_count") or 0) >= 1 and (payload.get("shell_count") or 0) > payload["solid_count"]:
        extra_shells = payload["shell_count"] - payload["solid_count"]
        notes.append(
            f"{payload['shell_count']} shells across {payload['solid_count']} solid(s) "
            f"({extra_shells} inner shell(s)): indicates a sealed internal void. "
            "Run `agentcad inspect <file> --cavity` or `agentcad render <file> --view iso,bottom,lower_iso --section x` "
            "to inspect whether a bottom/outer face closes the cavity."
        )
    if payload.get("is_valid") and (payload.get("solid_count") or 0) > 1:
        notes.append(
            f"{payload['solid_count']} separate closed solids: deliverable, but "
            "not one connected body. Bodies that only touch along an edge or "
            "at a corner stay separate after a fuse; overlap them if you want "
            "one solid."
        )
    validation = payload.get("validation") or {}
    if payload.get("is_valid") is False and validation.get("first_failure"):
        notes.append(
            f"is_valid: false because the {validation['first_failure']} layer "
            f"failed: {validation.get('message')}"
        )
    if payload.get("is_valid") is None:
        notes.append(
            "is_valid: null means a validation layer could not finish inside "
            "its budget; see validation.undetermined_layer. The shape was not "
            "classified as invalid."
        )
    return notes


def _topology_report(
    file_path: str,
    *,
    return_shape: bool = False,
    format_hint: str | None = None,
    validate_only: bool = False,
    tracker: _ValidationPhaseTracker,
    validation_profile: str = "deliverable",
):
    from agentcad.step_io import load_cad_shape
    from agentcad.validation import validate_shape

    with tracker.observe("native_load"):
        # Raw OCCT parser output is replaced by the structured error contract.
        with suppress_native_output():
            shape = load_cad_shape(file_path, format_hint=format_hint)

    with tracker.observe("structural_validation"):
        # M71: is_valid is the full deliverable verdict (kernel check, shell
        # closure, manifold mesh), not the kernel check alone. The mesh layer
        # runs in its own bounded worker; the kernel-only result stays
        # available as validation.layers.brep_check.
        report = validate_shape(shape, profile=validation_profile)
        # Loading happened in native_load; reflect its cost in the layer report
        # so the two views of the same work agree.
        native = tracker.entries.get("native_load") or {}
        if native.get("duration_ms") is not None:
            report["layers"]["kernel_load"]["duration_ms"] = native["duration_ms"]
        is_valid = report["is_valid"]
        validity_errors = list(report["layers"]["brep_check"].get("errors") or [])

    payload = {
        "command": "inspect",
        "status": "success",
        "file": file_path,
        "is_valid": is_valid,
        "validation": report,
    }
    if validity_errors:
        payload["validity_errors"] = validity_errors

    if validate_only:
        tracker.skip("topology_extraction", "Skipped by --validate-only.")
        if return_shape:
            return payload, shape
        return payload

    with tracker.observe("topology_extraction"):
        from OCP.ShapeAnalysis import ShapeAnalysis_Shell
        from OCP.TopAbs import (
            TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED,
            TopAbs_SHELL, TopAbs_SOLID,
        )
        from OCP.TopExp import TopExp, TopExp_Explorer
        from OCP.TopoDS import TopoDS
        from OCP.TopTools import (
            TopTools_IndexedDataMapOfShapeListOfShape,
            TopTools_IndexedMapOfShape,
        )

        with suppress_native_output():
            solid_count = 0
            exp = TopExp_Explorer(shape, TopAbs_SOLID)
            while exp.More():
                solid_count += 1
                exp.Next()

            shells = []
            exp = TopExp_Explorer(shape, TopAbs_SHELL)
            while exp.More():
                shell = TopoDS.Shell_s(exp.Current())
                sa = ShapeAnalysis_Shell()
                sa.LoadShells(shell)
                sa.CheckOrientedShells(shell, True)
                has_free = sa.HasFreeEdges()
                shell_face_count = 0
                face_exp = TopExp_Explorer(shell, TopAbs_FACE)
                while face_exp.More():
                    shell_face_count += 1
                    face_exp.Next()
                shells.append({
                    "closed": not has_free,
                    "face_count": shell_face_count,
                })
                exp.Next()

            face_map = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(shape, TopAbs_FACE, face_map)
            face_count = face_map.Extent()

            forward = reversed_count = 0
            exp = TopExp_Explorer(shape, TopAbs_FACE)
            while exp.More():
                orient = exp.Current().Orientation()
                if orient == TopAbs_FORWARD:
                    forward += 1
                elif orient == TopAbs_REVERSED:
                    reversed_count += 1
                exp.Next()

            edge_map = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(shape, TopAbs_EDGE, edge_map)
            edge_count = edge_map.Extent()

            # Build edge→face ancestry once. The previous nested traversal
            # rescanned every face and its edges for every edge (effectively
            # cubic on large compounds), which dominated fixture-202 inspect.
            edge_faces = TopTools_IndexedDataMapOfShapeListOfShape()
            TopExp.MapShapesAndAncestors_s(
                shape,
                TopAbs_EDGE,
                TopAbs_FACE,
                edge_faces,
            )
            free_edge_count = 0
            for i in range(1, edge_count + 1):
                edge = edge_map.FindKey(i)
                if (
                    not edge_faces.Contains(edge)
                    or edge_faces.FindFromKey(edge).Extent() < 2
                ):
                    free_edge_count += 1

        payload.update({
            "solid_count": solid_count,
            "shell_count": len(shells),
            "shells": shells,
            "face_count": face_count,
            "face_orientations": {
                "forward": forward,
                "reversed": reversed_count,
            },
            "edge_count": edge_count,
            "free_edge_count": free_edge_count,
        })

        from agentcad.edit_risk import classify_edit_risk
        risk = classify_edit_risk(
            face_count=face_count,
            edge_count=edge_count,
            is_valid=is_valid,
            free_edge_count=free_edge_count,
            validity_errors=validity_errors,
        )
        if risk:
            payload.update(risk)
    if return_shape:
        return payload, shape
    return payload
