import contextvars
import functools
import json
import os
import shlex
import sys
import time
from pathlib import Path

import click

from agentcad.project import ProjectError, format_response, get_project

from agentcad.session_log import SessionLogger
from agentcad.commands.check_spec import check_spec
from agentcad.commands.changes import changes
from agentcad.commands.cloud import cloud
from agentcad.commands.account import account
from agentcad.commands.context import context
from agentcad.commands.daemon_cmd import daemon
from agentcad.commands.diff import diff
from agentcad.commands.docs import docs
from agentcad.commands.export_cmd import export_cmd
from agentcad.commands.feedback import feedback
from agentcad.commands.import_cmd import import_cmd
from agentcad.commands.init import init
from agentcad.commands.instructions import instructions
from agentcad.commands.inspect_cmd import inspect_cmd
from agentcad.commands.measure import measure
from agentcad.commands.parts import parts_cmd
from agentcad.commands.render import render
from agentcad.commands.recover import recover
from agentcad.commands.promote import promote
from agentcad.commands.review import review_cmd
from agentcad.commands.run import _OUTPUT_DEPRECATION, candidate_scripts, run
from agentcad.commands.skill import skill
from agentcad.commands.subscribe import subscribe
from agentcad.commands.view import view
from agentcad.commands.viewer import viewer


_SCRIPT_EDIT_HELPERS = {
    "boss",
    "chamfer_edges",
    "cut_pocket",
    "fillet_edges",
    "load_step",
    "load_step_shape",
    "pick_edge",
    "pick_face",
    "shell_faces",
    "split_by_plane",
}


# Runtime placeholders keep the how-to guide aligned with the current project.
# A fresh/default project gets one build123d authoring guide; a CadQuery-pinned
# project gets a compatibility-only guide.
_GUIDE_TEMPLATE = """\
__AUTHORING_GUIDE__

REQUIRED WORKFLOW: INSPECT -> SPECIFY -> BUILD -> VALIDATE -> DELIVER
  1. Inspect every drawing, image, requirement, unit, view, or source CAD file.
     For edits, start with `agentcad inspect FILE --summary` and
     `agentcad measure FILE`; request --ids only when topology IDs are needed.
  2. Specify features, dimensions, counts, relationships, body expectations,
     assumptions, and deliverables before modeling. For edits, also specify the
     exact target, expected delta, and geometry that must stay unchanged.
  3. Build script.py using the authoring API above and surface geometry with
     show_object(). Check metrics without consuming a version:
       $ agentcad run script.py --label test --dry-run
     Then run for real. The live project viewer opens automatically:
       $ agentcad run script.py --label first --render iso
  4. Validate the returned outputs.step: read preview.png, measure dimensions
     and features, run check-spec when specified, and require top-level
     metrics.is_valid=true. For edits, prove the requested change and preserved
     geometry with the automatic previous/current comparison and numeric diff.
  5. Deliver only outputs.step and requested exports that passed validation.
     If a check fails, return to the earliest incorrect stage and iterate.

NAMED PARTS AND GROUPS
  Named outputs become stable reviewable parts:
    show_object(wheel, id="wheel_left", name="Left wheel",
                options={"color": "red", "part_of": "wheels"})
  Use `agentcad parts` after a run to list, isolate, hide, ghost, or focus
  captured parts and groups. Run `agentcad docs parts` for the full API.

EXPERIMENTAL CHANGE WORKFLOW (WIP)
  Explicitly include --experimental-changes on every change-workflow call.
  Ordinary run/import calls keep standard CAD behavior. --stage, --checks,
  --defer-checks and authored-run retry/status require the flag. Existing
  experimental requirements or unpromoted work cannot be bypassed by omitting it.
  agentcad changes list --experimental-changes
  agentcad changes show working --experimental-changes
  agentcad changes compare accepted working --experimental-changes
  These reads never select, accept, complete checks, or execute CAD. Use the
  returned r_ IDs for exact revisions; see `agentcad docs changes`.

EXAMPLE SESSION
  $ agentcad init --name myproject__INIT_RUNTIME__
  {"command": "init", "status": "success", "project": "myproject",
   "runtime": "__RUNTIME__"}
  # Follow Inspect -> Specify -> Build (see `agentcad docs workflow`), then:
  $ agentcad run script.py --label first --render iso
  {"command": "run", "status": "success", "runtime": "__RUNTIME__",
   "output_type": "single_part", "version": 1, "label": "first",
   "artifact_created": true,
   "outputs": {"step": "v1_first/output.step", "script": "v1_first/script.py"},
   "viewer": "v1_first/viewer.html", "viewer_glb": "v1_first/output.glb",
   "project_viewer": {"url": "http://127.0.0.1:PORT/projects/TOKEN/",
                      "latest_version": 1, "opened": true, "reused": false},
   "metrics": {"dimensions": {"x": 10.0, "y": 20.0, "z": 5.0},
               "volume": 1000.0, "is_valid": true, ...},
   "preview": "v1_first/preview.png"}

VERSION OUTPUTS
  To separate generated files from source, set build_dir = "./build" in
  agentcad.toml before init, or pass --build-dir PATH to a command. Relative
  build paths resolve from the project root. --label names a version;
  --output is only its deprecated alias. See `agentcad docs artifacts`.

  A successful first run creates:
    v1_first/
      output.step       STEP geometry
      output.glb        GLB backing viewer.html (normally; skipped by fast path)
      script.py         copy of the executed script
      meta.json         full run metadata, including runtime and parts
      preview.png       4-view composite: top, bottom, upper iso, lower iso
      diff_side.png     side-by-side vs. prior success (from v2 onward)
      diff_overlay.png  centered 2D projection map vs. prior (from v2 onward)
      diff_volume.png   source-frame shared/reference-only/candidate-only
                        3D volume vs. prior (from v2 onward, valid solids)
      diff_volume.glb   interactive colored geometry backing the 3D volume map
      viewer.html       immutable review snapshot (live project opens automatically;
                        from v2: A=previous, B=current)
      renders/          requested PNG views

  The viewer can inspect parts and groups, compare versions, and export an
  on-demand turntable GIF. When used by itself, `--no-preview` skips only
  preview.png and per-part previews; viewer.html, its GLB, and diff PNGs still
  generate. `--no-view` prevents the automatic browser launch without removing
  viewer artifacts.
  Share project_viewer.url for a stable local page that follows successful
  builds, reuses an active tab, and preserves compatible camera/review state.
  The viewer field remains the immutable snapshot for this particular version.
  `--no-diff` skips automatic comparison with the prior version; an explicit
  `agentcad diff` remains available. Combine
  `--no-preview --no-diff --no-view` for the core-only fast path: output.step,
  the saved script, meta.json (including metrics), and only explicitly
  requested exports.

COMMAND REFERENCE: CREATE AND IMPORT
  agentcad init [--name NAME]__INIT_RUNTIME_OPTION__ [--force]
    __INIT_COMMAND_DESCRIPTION__
    --force replaces an existing manifest.

  agentcad run SCRIPT --label LABEL [OPTIONS]
    Execute a script and produce a versioned STEP, metrics, viewer, and preview.
    Passing a STEP/STP/BREP path dispatches to `agentcad import` automatically.
    --label LABEL        Name this version; outputs.step is the artifact path.
                         Required unless --dry-run.
    --output LABEL       Deprecated compatibility alias for --label. It never
                         denotes an output path.
    --idempotency-key KEY Save before sending; retry identical source/options
                         without executing again. Repairs need a new key.
    --status             Read a run by key without SCRIPT or --label, including
                         after source edits/removal. See docs run-retries.
    --render VIEWS       Named views, `all`, angle azimuth:elevation, or a mix:
                         front,right,45:30
    --export FORMATS     Comma-separated stl, glb, obj, 3mf. Explicit GLB appears in
                         outputs.glb; viewer_glb normally generates separately.
                         Normal mode: STEP is always produced; read outputs.step.
                         With --stage, prepare diagnostics from change.geometry.
    --preview / --no-preview
                         Generate or skip the agent-readable composite and
                         per-part previews. Preview is on by default (~2-4s).
                         Staged candidates prepare views separately.
    --view / --no-view   Open or reuse the live project after success (default on).
                         From v2, previous/current comparison is preloaded.
    --diff / --no-diff   Generate or skip automatic comparison with the prior
                         successful version (default on).
    --params K=V,...     Override top-level constants; values may be numbers,
                         booleans, or strings.
    __RUN_RUNTIME_HELP__
    --dry-run            Return validation and metrics without consuming a
                         version or writing artifacts. --label is optional.

  agentcad import FILE [--label LABEL] [--init] [--no-diff]
    Adopt STEP/STP/BREP as a versioned baseline with provenance. --init creates
    a manifest when needed. Later render, view, measure, parts, and diff commands
    work on an imported version like a scripted one. --no-diff skips the
    automatic prior-version comparison without disabling explicit diff commands.

COMMAND REFERENCE: RENDER, EXPORT, AND REVIEW
  agentcad viewer [open|configure|status|stop]
    Open or configure the live project (default: open), inspect the local
    service, or stop it. Its URL survives service restarts; the next viewed
    build starts it again.

  agentcad render STEP --view SPEC [OPTIONS]
    Render PNGs after a run. SPEC accepts named views, `all`, custom
    azimuth:elevation, or a mix. Camera options: --zoom N, --size WxH,
    --msaa N, --focus x,y,z, --no-fit, and --name LABEL (single view only).

  agentcad export STEP --format stl,glb,obj,3mf
    Export one or more mesh formats. GLB auto-colors individual solids.

  agentcad view FILE [FILE_B] [--overlay] [--measure] [--spec spec.json]
    Open an explicit browser review for STEP/STP or GLB; STEP auto-converts.
    A second file opens synchronized A/B comparison, or a blue/orange overlay
    with --overlay. Two STEP files also produce centered 2D projection and
    source-frame 3D volume artifacts. --measure embeds geometry measurements;
    --spec runs the checklist and opens Spec check mode. Measurement and spec
    review require STEP/STP source geometry.

  agentcad diff REF1 REF2 [--visual] [--overlay]
    Compare version metrics, outputs, parameters, and parts. Refs may be version
    numbers, labels, or STEP/BREP paths. Closed solids also return actual shared,
    reference-only, and candidate-only source-frame volumes; no alignment is
    applied. --visual opens the browser comparison and writes colored volume
    artifacts; --overlay selects its tinted interactive mode.
    Comparison responses expose comparison_phases; read each status and
    duration_ms to distinguish source loading, rendering, 2D projection,
    exact_3d_comparison, approximate_3d_comparison, artifact export, and viewer
    generation.
    Exact 3D work runs in a terminable worker with a 30s default budget.
    Set AGENTCAD_DIFF_TIMEOUT_S=N to override it; 0 disables this dedicated
    limit for diagnostics. A timeout preserves completed projection results
    and the committed version, then automatically runs a bounded approximate
    voxel comparison. Approximate results report method, resolution_mm, and a
    non-strict error_estimate; its absolute_volume values are heuristic errors,
    not measurements. Exact diagnostics remain in exact_attempt.
    Set AGENTCAD_APPROX_DIFF_TIMEOUT_S or AGENTCAD_APPROX_RESOLUTION_MM to tune
    the fallback. Exact results use independent inputs and one non-destructive
    exact partition. Native diagnostics appear at comparison_3d.kernel for an
    exact result and comparison_3d.exact_attempt.kernel after fallback;
    exact_partition_runs distinguishes that pass from compound canonicalization,
    and repeated native messages include counts. volume_semantics explains
    compound overlap only when applicable.
    Impossible or non-conserving volumes are rejected. If exact volumes are needed,
    retry `agentcad diff OLD NEW` with a larger budget instead of rerunning CAD.

  agentcad parts list REF
  agentcad parts show REF PART_ID
    List captured parts/groups or return one stable part record. REF may be a
    number, vN, label, version directory, current, or latest.

  agentcad parts view REF [--isolate ID] [--hide ID] [--ghost-rest] [--focus ID]
                          [--isolate-group GROUP] [--hide-group GROUP]
                          [--focus-group GROUP] [--label TEXT] [--note TEXT]
                          [--no-open]
    Open a part review handoff in the canonical live viewer with comments
    enabled. Repeat --isolate/--hide for parts, or --isolate-group/--hide-group
    for groups; use --ghost-rest, --focus, --focus-group, --label, --note, and
    --no-open as needed. Part visibility is temporary; submitted comments are saved.

  agentcad review list [--status open]
  agentcad review show COMMENT_ID
  agentcad review comment --message TEXT --part PART_ID [--version REF]
                          [--scope current|previous|both] [--point-mm X,Y,Z]
  agentcad review reply COMMENT_ID --message TEXT [--version REF]
  agentcad review resolve COMMENT_ID [--message TEXT] [--version REF]
  agentcad review reopen COMMENT_ID [--message TEXT]
    Read and participate in spatial review threads. Agents may initiate an open
    thread on a named part; humans and agents may both
    reply, resolve, and reopen; actor, message, timestamp, and revision history
    are retained. `mark-addressed` remains available for compatibility.
    Use the canonical live viewer (`agentcad viewer open`, `agentcad view`,
    `agentcad parts view`, or `project_viewer.url`) to add comments.
    `agentcad review --build-dir PATH ...` selects an independent build history.

COMMAND REFERENCE: VERIFY AND DEBUG
  agentcad measure FILE [OPTIONS]
    Return dimensions, metrics, and compact feature summaries for STEP/STP/BREP.
    --features includes full solid/face/edge lists; --cylinders-only trims the
    response. Filter cylinder buckets with --diameter N [--tolerance N] and
    --axis +/-x|+/-y|+/-z|other. Lists are capped; use --limit or --no-limit.

  agentcad check-spec FILE SPEC.json
    Compare cylindrical features to an explicit checklist. Example:
      {"features":[{"name":"bolt_holes","type":"cylinder",
                    "diameter_mm":6,"count":4}]}
    `status: success` means the check ran; inspect `passed` to determine whether
    the model meets the spec. Results include matches, missing features, and
    count errors. Specs may set diameter/count tolerances and an axis.

  agentcad inspect FILE [--validate-only] [--validation-timeout SECONDS]
                        [--ids] [--summary] [--limit N|--no-limit]
  agentcad inspect IMPORTED_STEP [--id TYPED_ID] --image [--isolate]
    Retrieve an overall or ID-targeted four-view PNG with dimensions and labels.
    --isolate requires --id. Images and build123d selectors use the same IDs.
  agentcad inspect IMPORTED_STEP --report [--no-images] [--max-images 0..9]
                        [--text-budget N]
    Bounded quality/inventory report and ranked part/face-edge sample bundle.
    Context window and image-token cost remain explicitly unknown.
    Report recognized format and, for STEP/STP/BREP, solids, shells, face
    orientations, edges, free edges, and validity. --summary clusters topology;
    --ids returns 1-indexed feature IDs used by editing helpers. Lists are capped
    unless --no-limit is requested. Validation reports native_load,
    structural_validation, topology_extraction, and feature_extraction phases.
    --validate-only skips deep topology; AGENTCAD_INSPECT_TIMEOUT_S configures
    the same budget as --validation-timeout (90s default, 0 disables it).

COMMAND REFERENCE: PROJECT AND INTEGRATIONS
  agentcad context
    Return project name, current version, version history, pending review
    feedback, tool version, and interrupted versions needing recovery.

  agentcad recover VERSION_DIR [--make-current]
    Validate an interrupted directory's output.step and safely restore its
    metadata/history entry with atomic JSON replacements. Recovery never deletes
    the directory, STEP, or source files and does not change current unless
    --make-current is explicitly passed.

  agentcad docs [SECTION] [--runtime ENGINE]
    Read the full built-in documentation or one section. Useful sections include
    quickstart, preamble, commands, workflow, recovery, render, measure,
    check-spec, inspect, parts, editing, helpers, patterns, runtimes, feedback,
    and mcp.

  agentcad instructions install
    Install or refresh the full agent guide in AGENTS.md/CLAUDE.md so future
    agents receive it automatically. `agentcad init` runs this by default.

  agentcad skill install
  agentcad skill show
    Install or refresh the Claude Code skill in the current project (also run
    by `agentcad init` by default), or return its content as JSON for another
    agent integration.

  agentcad feedback
  agentcad feedback --template --output feedback.md
  agentcad feedback --file feedback.md [--local-only | --send]
  agentcad feedback "MESSAGE" [--local-only | --send]
  agentcad feedback "MESSAGE" --diagnostics [--max-entries N]
  agentcad feedback --send-diagnostics reviewed.json --send
    Record quick notes or guided reports locally. The human can enable/revoke
    brief observation + version sharing in the viewer's Feedback sharing panel.
    --send is for a human-requested one-off upload; no diagnostics are attached.
    --diagnostics previews the complete LOCAL payload for review and redaction.
    --send-diagnostics requires explicit human authorization of that payload.
    --local-only suppresses automatic sharing. --file - reads stdin.
    Explicit --template without --output exports Markdown rather than JSON.

  agentcad subscribe EMAIL
    Request product updates. Subscription uses email confirmation (double opt-in).

JSON RESPONSE CONTRACT
  Agent-facing command results are JSON with "command" and "status" keys.
  Successful `run` results also include "runtime". Run-specific statuses:
    "success"          primary command work completed; inspect artifact statuses.
                       sketch_only=true: the script called only show_regions();
                       region maps written in vN_LABEL_sketch/ (uses a version
                       number), no STEP, current unchanged
    "failed"           script execution failed; consumes a version and creates
                       v{N}_{label}_failed/ with the script and metadata
    "error"            CLI/input error; no accepted CAD output
    "validation_error" static script check failed; no numbered version;
                       source and diagnostics may be retained under change
    "invalid_geometry" script/import produced an invalid final B-rep; records
                       a numbered diagnostic attempt unless --dry-run, writes no
                       STEP, and does not advance current; see
                       version_recorded/current_advanced

  Run/import metrics include bounding_box, dimensions, volume, surface_area,
  center_of_mass, face_count, edge_count, is_valid, and reliable. is_valid is
  the selected profile's verdict: by default the kernel check, closed shells,
  and manifold mesh. Kernel mode skips closure/mesh; true there does not
  establish delivery readiness. Run delivery_readiness.ready requires every
  deliverable geometry gate, with skipped/incomplete gates named. Declared
  failed, pending or stale specs also block delivery; recheck the same spec.
  metrics.is_valid=false takes the invalid_geometry path with
  validation.first_failure named; null means a layer could not finish.
  --dry-run is explicitly metrics only. Check
  metrics before rendering; visual appearance alone does not prove dimensional
  correctness. See `agentcad docs validation`.

  Materialized run/import responses separate `core.status` from `artifacts`.
  Core success is committed before optional work. Each artifact reports pending,
  success, unavailable, timeout, failed, or skipped; a non-success artifact does
  not reverse core success or remove the registered STEP. Keep and use that STEP;
  retry only the optional render/view work if you need it.

  Normal acceptance returns a durable `promotion` receipt for the exact checked
  revision. `not_promoted` with selection_changed means a newer edit superseded
  this build; its diagnostic geometry remains retained and current is unchanged.
  Inspect/reconcile before rerunning the current script or import. This conflict
  is separate from a measured geometry failure. See `agentcad docs check-spec`
  for retained requirements, receipts, and delayed automatic acceptance.

  Use run/import --stage to save a checked experiment without replacing the
  accepted model. Open it with view REVISION, then accept its saved bytes with
  promote REVISION --idempotency-key KEY. Read promote --idempotency-key KEY
  --status after interruption; repeat the same key to resume/replay safely.
  See `agentcad docs promote`.

SPEC AND MEASUREMENT CHECKS
  When requirements include explicit holes, bores, diameters, counts, or
  overall dimensions:
    1. Check run.metrics: dimensions, volume, face_count, and is_valid.
    2. Read preview.png and, when iterating, diff_side.png.
    3. Run `agentcad measure` on output.step.
    4. Run `agentcad check-spec` for explicit cylindrical requirements.
       Revise before marking the model done when `passed` is false.
    5. Run `agentcad inspect` when an existing source CAD file or successful
       output STEP has topology that looks wrong. An `invalid_geometry` run has
       no output STEP; repair its recorded script/source using response metrics.
    6. Review the automatically opened viewer with the user. Use
       `agentcad view old.step new.step` for an explicit non-adjacent comparison.

DEBUGGING
  Geometry wrong? Check metrics first — volume and dimensions catch most issues.
  $ agentcad run script.py --label test --dry-run        # metrics, no disk artifacts
  $ agentcad measure v1_test/output.step                  # dimensions + feature sizes
  $ agentcad check-spec v1_test/output.step spec.json     # compare against intended features
  $ agentcad inspect v1_test/output.step                  # successful STEP deep-dive

  Geometry edits belong in script.py or an imported model's edit.py; helper
  names such as fillet_edges are Python calls, not top-level commands. A failed
  run returns outputs.step=null and an exact rerun command. Never repair STEP by
  writing or truncating text; use agentcad run or import so the CAD kernel writes it.
    Hollow shape?     -> free_edge_count > 0, shell not closed
    Inverted normals? -> face_orientations imbalanced
    Invalid?          -> is_valid: false
  $ agentcad render v1_test/output.step --view all        # visual from 4 angles

MCP INTEGRATION
  Install the extra and add agentcad to .mcp.json for Claude Code, Cursor,
  Windsurf, or another MCP-compatible agent:

    $ pip install 'agentcad[mcp]'
    {"agentcad": {"command": "python", "args": ["-m", "agentcad.mcp"]}}

  This exposes agentcad operations as native agent tools.
"""


_BUILD123D_AUTHORING_GUIDE = """BUILD123D AUTHORING
  New agentcad projects use build123d. Scripts call show_object() to surface
  geometry; use show_assembly() for intentional multi-body ShapeList/list
  output. build123d primitives and agentcad edit helpers are pre-injected:

    box = Box(10, 20, 5)
    show_object(box)

  Start here:

    $ agentcad init --name myproject
    $ agentcad docs preamble     # pre-injected build123d names
    $ agentcad docs quickstart   # first-script walkthrough
    $ agentcad docs examples     # worked build123d examples
    $ agentcad docs patterns     # idioms + footguns

  Pick sketch profiles by number: show_regions(sketch_regions(...)) writes a
  numbered region map, then extrude the picked regions. See `docs patterns`.

  CadQuery compatibility remains available for existing projects and scripts
  via the optional extra: pip install "agentcad[cadquery]". It is not part of
  the default install. See `agentcad docs runtimes` for the workflow.
"""


_CADQUERY_AUTHORING_GUIDE = """CADQUERY COMPATIBILITY AUTHORING
  This project is pinned to the CadQuery compatibility runtime, which needs
  the optional extra: pip install "agentcad[cadquery]". Scripts call
  show_object() to surface geometry, and the CadQuery preamble is pre-injected:

    box = cq.Workplane('XY').box(10, 20, 5)
    show_object(box)

  Use the project-scoped compatibility docs:

    $ agentcad docs preamble
    $ agentcad docs quickstart
    $ agentcad docs patterns

  Keep this project on one authoring API. A one-off build123d run requires an
  explicit runtime override; new projects use build123d by default.
"""


def _build_guide(runtime: str = "build123d") -> str:
    init_runtime = "" if runtime == "build123d" else f" --runtime {runtime}"
    authoring_guide = (
        _CADQUERY_AUTHORING_GUIDE
        if runtime == "cadquery"
        else _BUILD123D_AUTHORING_GUIDE
    )
    if runtime == "cadquery":
        init_runtime_option = " --runtime cadquery"
        init_description = (
            "Initialize a CadQuery compatibility project. The runtime pin keeps "
            "run, docs, help, and skill on the same API."
        )
        run_runtime_help = (
            "--runtime ENGINE     Explicit one-off override of this\n"
            "                         compatibility project's runtime."
        )
    else:
        init_runtime_option = ""
        init_description = (
            "Initialize a build123d project. Subsequent run, docs, help, and "
            "skill commands follow that project mode."
        )
        run_runtime_help = (
            "--runtime ENGINE     Explicit compatibility override; see\n"
            "                         `agentcad docs runtimes`."
        )
    return (
        _GUIDE_TEMPLATE
        .replace("__AUTHORING_GUIDE__", authoring_guide)
        .replace("__INIT_RUNTIME_OPTION__", init_runtime_option)
        .replace("__INIT_COMMAND_DESCRIPTION__", init_description)
        .replace("__RUN_RUNTIME_HELP__", run_runtime_help)
        .replace("__RUNTIME__", runtime)
        .replace("__INIT_RUNTIME__", init_runtime)
    )


class _InvocationOutput:
    """Output state owned by one ``agentcad`` command invocation.

    It records everything the command echoes (for the session log and live
    viewer) and rewrites JSON responses for the invocation's project layout.
    """

    def __init__(self, ctx):
        self.ctx = ctx
        self.captured = []
        self.complete_result = None

    def process(self, message, err):
        if message is not None and not err:
            layout = self.ctx.meta.get("project_layout")
            if layout is not None:
                try:
                    payload = json.loads(message)
                    if isinstance(payload, dict) and "command" in payload:
                        from agentcad.change_retention import attach_change

                        payload = attach_change(payload)
                        from agentcad.working_viewer import finish_response as finish_working_view
                        payload = finish_working_view(payload)
                        from agentcad.change_recovery import finish_response as finish_recovery
                        payload = finish_recovery(payload)
                        from agentcad.experimental_changes import present
                        payload = present(payload)
                        if payload.get("command") == "import":
                            from agentcad.import_requests import finish_response
                            payload = finish_response(payload)
                        elif payload.get("command") == "run":
                            from agentcad.run_requests import finish_response
                            payload = finish_response(payload)
                        from agentcad.inspection_delivery import apply_delivery
                        from agentcad.experimental_inspect import present
                        formatted = present(format_response(payload, layout))
                        if self.ctx.meta.get("inspection_delivery_policy") is not None:
                            # Presentation may omit viewer fields; lifecycle
                            # decisions must still use the complete outcome.
                            self.complete_result = formatted
                        message = json.dumps(apply_delivery(formatted, layout, self.ctx))
                except (TypeError, json.JSONDecodeError):
                    pass
        if message is not None:
            self.captured.append(str(message))
        return message


# The invocation currently producing output. A context variable, not a
# per-command swap of ``click.echo``: the daemon is forked from inside a
# running command, and a swapped-in echo closure would follow it there and
# reformat every later project's output with the spawning project's layout.
# ``contextvars.Context().run`` gives daemon requests a clean slate.
#
# Context variables do not propagate into new threads on Python 3.10-3.12: a
# ``threading.Thread`` starts with an empty context. Anything a command echoes
# from a worker thread would skip the project formatting and session capture,
# so commands must echo from the thread that runs the command.
_INVOCATION_OUTPUT = contextvars.ContextVar("agentcad_invocation_output", default=None)
# If this module is imported a second time (``python -m agentcad.cli`` runs it
# as ``__main__`` and the daemon later imports ``agentcad.cli``), wrap the
# real echo rather than the first copy's wrapper. Only agentcad's own wrapper
# is unwrapped; any other ``click.echo`` replacement is kept as is.
_CLICK_ECHO = getattr(click.echo, "_agentcad_click_echo", click.echo)


@functools.wraps(_CLICK_ECHO)
def _echo(message=None, file=None, nl=True, err=False, color=None):
    output = _INVOCATION_OUTPUT.get()
    if output is not None:
        message = output.process(message, err)
    return _CLICK_ECHO(message, file=file, nl=nl, err=err, color=color)


_echo._agentcad_click_echo = _CLICK_ECHO

# Installed once per process. Commands keep calling ``click.echo``; the
# per-invocation behavior lives in ``_INVOCATION_OUTPUT``.
click.echo = _echo


class _LoggingGroup(click.Group):
    """Click Group that auto-logs every command invocation to session.jsonl."""

    def main(
        self,
        args=None,
        prog_name=None,
        complete_var=None,
        standalone_mode=True,
        **extra,
    ):
        """Run Click while keeping every usage failure on the JSON contract."""
        raw_args = list(sys.argv[1:] if args is None else args)
        try:
            return super().main(
                args=raw_args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
        except click.UsageError as exc:
            click.echo(json.dumps(self._usage_error_payload(exc, raw_args)))
            if standalone_mode:
                raise SystemExit(exc.exit_code)
            raise

    def parse_args(self, ctx, args):
        # CliRunner and MCP pass request-specific args without changing sys.argv.
        # Copy before Click consumes them, and keep them on this invocation only.
        ctx.meta["invocation_argv"] = list(args)
        return super().parse_args(ctx, args)

    def _usage_error_payload(self, exc, raw_args):
        command = (
            raw_args[0]
            if raw_args and not raw_args[0].startswith("-")
            else None
        )
        message = exc.format_message()
        if isinstance(exc, click.NoSuchOption):
            error_kind = "unknown_option"
            invalid_option = exc.option_name
        elif isinstance(exc, click.BadOptionUsage):
            error_kind = (
                "missing_parameter"
                if "requires an argument" in message
                else "usage_error"
            )
            invalid_option = exc.option_name
        elif isinstance(exc, click.MissingParameter):
            error_kind = "missing_parameter"
            invalid_option = (
                exc.param_hint if exc.param_type == "option" else None
            )
        elif isinstance(exc, click.BadParameter):
            error_kind = "invalid_value"
            invalid_option = None
            param = getattr(exc, "param", None)
            if isinstance(param, click.Option) and param.opts:
                invalid_option = param.opts[0]
        elif message.startswith("No such command"):
            error_kind = "unknown_command"
            invalid_option = None
        else:
            error_kind = "usage_error"
            invalid_option = getattr(exc, "option_name", None)

        if command in self.commands:
            command_obj = self.commands[command]
            usage_ctx = click.Context(
                command_obj,
                info_name=f"agentcad {command}",
            )
            usage = command_obj.get_usage(usage_ctx).strip()
            next_actions = [f"agentcad {command} --help"]
        else:
            usage = (
                exc.ctx.get_usage().strip()
                if exc.ctx is not None
                else "Usage: agentcad [OPTIONS] COMMAND [ARGS]..."
            )
            next_actions = ["agentcad --help"]

        if error_kind == "unknown_command" and command:
            if command in _SCRIPT_EDIT_HELPERS:
                message = (
                    f"`{command}` is a script helper, not a top-level "
                    "AgentCAD command. Call it inside edit.py, then run the "
                    "script to create a STEP."
                )
            else:
                message = (
                    f"`{command}` is not a top-level AgentCAD command. "
                    "AgentCAD geometry edits are written in a Python script "
                    "such as edit.py, then executed with `agentcad run`."
                )
            if Path("edit.py").is_file():
                run_action = "agentcad run edit.py --label recovered-edit"
                if not get_project().manifest_path.is_file():
                    run_action = (
                        "agentcad init --name recovered && " + run_action
                    )
                next_actions = [run_action]
            else:
                next_actions = ["agentcad docs editing"]

        payload = {
            "command": command,
            "status": "error",
            "error_kind": error_kind,
            "message": message,
            "usage": usage,
            "invalid_option": invalid_option,
            "next_actions": next_actions,
        }
        if command == "run":
            label, used_output = self._run_label_from_args(raw_args)
            payload.update({
                "label": label,
                "artifact_created": False,
                "outputs": {"step": None},
            })
            if used_output:
                payload["deprecation"] = _OUTPUT_DEPRECATION
            self._add_run_recovery(payload, raw_args, label)
        return payload

    # Tool bridges that forward argv verbatim (jdilla1277/agentcad#193) hand
    # agents the raw Click message, so every `run` usage error carries a
    # copyable corrected command: the script and label that parsed, every
    # other valid option kept, and only the offending token removed.
    _RUN_CANONICAL = "agentcad run SCRIPT --label LABEL"
    # Spellings agents use when they mistake the script positional for an option.
    _RUN_SCRIPT_OPTION_SPELLINGS = ("--script", "--file", "--path")
    _RUN_LABEL_OPTIONS = ("--label", "--output")

    def _add_run_recovery(self, payload, raw_args, label):
        run_command = self.commands["run"]
        value_options, flag_options = set(), set()
        for param in run_command.params:
            if not isinstance(param, click.Option):
                continue
            spellings = (*param.opts, *param.secondary_opts)
            (flag_options if param.is_flag else value_options).update(spellings)
        script, kept = self._recover_run_argv(
            raw_args[1:], value_options, flag_options, payload["invalid_option"],
        )

        message = payload["message"].rstrip()
        if not message.endswith((".", "?", "!")):
            message += "."
        candidates = candidate_scripts() if script is None else []
        if script is None and len(candidates) == 1:
            script = candidates[0]
            message += f" Using the only Python script here: {script}."
        elif script is None:
            message += " Replace SCRIPT with the path to your Python CAD script."
            if candidates:
                message += f" Python scripts here: {', '.join(candidates)}."
        if label is None and "--dry-run" not in kept:
            message += (
                " --label names this version; replace LABEL with any short "
                "name, for example v1."
            )

        invalid_option = payload["invalid_option"]
        if invalid_option == "--runtime" and payload["error_kind"] == "invalid_value":
            from agentcad.project import resolve_project
            from agentcad.runners.dispatch import DEFAULT_RUNTIME

            # Click rejects the choice before project_options runs. Honor the
            # recovered --build-dir instead of inspecting an unrelated history.
            build_dir = None
            for index, token in enumerate(kept):
                if token == "--build-dir" and index + 1 < len(kept):
                    build_dir = kept[index + 1]
                elif token.startswith("--build-dir="):
                    build_dir = token.partition("=")[2]
            try:
                configured = resolve_project(build_dir).read_manifest().get("runtime")
            except ProjectError:
                configured = None
            message += (
                " --runtime names the CAD library, not the language; scripts "
                "are always Python. Omit it to use the project runtime."
            )
            if configured in {"build123d", "cadquery"}:
                message += f" This project uses {configured} (--runtime {configured})."
            else:
                message += (
                    f" Unpinned projects detect source syntax, then default to "
                    f"{DEFAULT_RUNTIME}; supported runtimes are build123d and cadquery."
                )
        elif (
            payload["error_kind"] == "unknown_option"
            and invalid_option in self._RUN_SCRIPT_OPTION_SPELLINGS
        ):
            message += (
                " The script path is the positional argument after `run`, "
                "not an option."
            )
        elif payload["error_kind"] == "usage_error" and message.startswith(
            "Got unexpected extra argument"
        ):
            message += " `run` takes exactly one script path."

        argv = ["agentcad", "run", script if script is not None else "SCRIPT"]
        if label is not None and str(label).startswith("-"):
            argv.append(f"--label={label}")
        elif label is not None:
            argv += ["--label", str(label)]
        elif "--dry-run" not in kept:
            argv += ["--label", "LABEL"]
        argv += kept
        payload["message"] = f"{message} Canonical form: {self._RUN_CANONICAL}."
        payload["canonical_command"] = self._RUN_CANONICAL
        payload["next_actions"] = [shlex.join(argv), *payload["next_actions"]]

    @classmethod
    def _recover_run_argv(cls, run_args, value_options, flag_options, invalid_option):
        """Return ``(script, kept_options)`` from `run` argv.

        The script is the first positional, or the value of ``--script X`` /
        ``--script=X`` when an agent mistakes the positional for an option.
        Click cannot say whether an unknown option such as ``--wat`` consumed
        the token after it, so a positional in that spot only counts as the
        script when it exists on disk; a later unambiguous positional wins
        over it. ``kept_options`` are the recognised options in their
        original order minus the label options (re-emitted by the caller),
        the option Click rejected, unknown options, and extra positionals.
        """
        # Split ``--opt=value`` but remember the value was attached: attached
        # values may start with a dash (``--render=-45:30``), so they must not
        # be mistaken for the next option.
        tokens, attached = [], []
        for token in run_args:
            name, sep, value = token.partition("=")
            if sep and name.startswith("--"):
                tokens.extend([name, value])
                attached.extend([False, True])
            else:
                tokens.append(token)
                attached.append(False)

        script, kept = None, []
        script_ambiguous = False
        after_unknown_option = False
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if attached[index] or not token.startswith("-"):
                ambiguous = after_unknown_option
                after_unknown_option = False
                if not ambiguous and (script is None or script_ambiguous):
                    script, script_ambiguous = token, False
                elif ambiguous and script is None and Path(token).is_file():
                    script, script_ambiguous = token, True
                index += 1
                continue
            after_unknown_option = False
            takes_value = token in value_options or token in cls._RUN_SCRIPT_OPTION_SPELLINGS
            has_attached_value = index + 1 < len(tokens) and attached[index + 1]
            value = (
                tokens[index + 1]
                if takes_value and index + 1 < len(tokens)
                and (attached[index + 1] or not tokens[index + 1].startswith("-"))
                else None
            )
            if token in cls._RUN_SCRIPT_OPTION_SPELLINGS:
                if value and (script is None or script_ambiguous):
                    script, script_ambiguous = value, False
            elif token not in value_options and token not in flag_options and token != "--help":
                after_unknown_option = True
            elif (
                token != invalid_option
                and token not in cls._RUN_LABEL_OPTIONS
                and token != "--help"
                and (token in flag_options or value is not None)
            ):
                # A dash-prefixed value must stay attached to survive a re-parse.
                if value is not None and value.startswith("-"):
                    kept.append(f"{token}={value}")
                else:
                    kept.append(token)
                    if value is not None:
                        kept.append(value)
            # An attached fragment belongs to this option even when the option
            # is a flag and Click rejects the value (for example
            # ``--dry-run=true``). Never reinterpret that fragment as SCRIPT.
            index += 2 if value is not None or has_attached_value else 1
        return script, kept

    @staticmethod
    def _run_label_from_args(raw_args):
        label = None
        used_output = False
        for index, token in enumerate(raw_args):
            for option in ("--label", "--output"):
                if token == option:
                    value = (
                        raw_args[index + 1]
                        if index + 1 < len(raw_args)
                        and not raw_args[index + 1].startswith("-")
                        else None
                    )
                else:
                    prefix = f"{option}="
                    if not token.startswith(prefix):
                        continue
                    value = token[len(prefix):]
                if option == "--label":
                    label = value
                else:
                    used_output = True
                    if label is None:
                        label = value
        return label, used_output

    def format_epilog(self, ctx, formatter):
        # Write the guide verbatim rather than passing it through Click's
        # paragraph wrapper. Shell snippets and JSON examples must retain their
        # line breaks to work as an agent-readable docs page.
        from agentcad.runners.dispatch import project_runtime, DEFAULT_RUNTIME
        rt = project_runtime() or DEFAULT_RUNTIME
        formatter.write("\n")
        formatter.write(_build_guide(rt))
        formatter.write("\n")

    def invoke(self, ctx):
        output = _InvocationOutput(ctx)
        captured = output.captured
        project_root = Path.cwd()
        ctx.meta["viewer_started_ns"] = time.time_ns()

        token = _INVOCATION_OUTPUT.set(output)
        try:
            return super().invoke(ctx)
        except ProjectError as exc:
            ctx.meta["project_error"] = True
            ctx.meta["command_exit_code"] = 1
            payload = exc.payload(ctx.invoked_subcommand or "unknown")
            if ctx.invoked_subcommand == "run":
                payload.update(label=ctx.meta.get("run_label"), artifact_created=False,
                               outputs={"step": None})
            click.echo(json.dumps(payload))
            sys.exit(1)
        except click.exceptions.Exit:
            # Help and explicit Click exits are control flow, not import failures.
            raise
        except Exception as exc:
            # Import has no run-style outer recovery boundary. Once its source
            # is retained, preserve unexpected parser/metric failures as a
            # structured terminal attempt rather than leaving an empty stdout.
            attempt = ctx.meta.get("change_attempt")
            if attempt is None and ctx.invoked_subcommand != "import":
                raise
            ctx.meta["command_exit_code"] = 1
            click.echo(json.dumps({
                "command": ctx.meta.get("change_command", ctx.invoked_subcommand),
                "status": "error",
                "message": f"Internal error: {type(exc).__name__}: {exc}",
            }))
            sys.exit(1)
        finally:
            _INVOCATION_OUTPUT.reset(token)
            self._log_session(ctx, captured)
            self._record_live_build(ctx, captured, project_root, sys.exc_info()[1],
                                    complete_result=output.complete_result)

    def _record_live_build(self, ctx, captured, root, exception=None, *, complete_result=None):
        if ctx.meta.get("working_viewer_handled"):
            return
        if ctx.meta.get("project_error") or ctx.meta.get("project_dry_run") or ctx.meta.get("import_replay") or ctx.meta.get("run_replay"):
            return
        layout = ctx.meta.get("project_layout")
        if layout is not None:
            root = layout.build_root
        if ctx.invoked_subcommand not in ("run", "import") or ctx.meta.get("viewer_dry_run"):
            return
        if not ctx.meta.get("experimental_changes"):
            try:
                from agentcad.working_viewer import use_standard
                use_standard(root)
            except Exception:
                pass  # Viewer availability cannot change an ordinary CAD result.
        result = complete_result or {}
        for line in reversed(captured) if complete_result is None else ():
            try:
                candidate = json.loads(line)
                if isinstance(candidate, dict):
                    result = candidate
                    break
            except (ValueError, TypeError):
                continue
        if result.get("via") == "daemon":
            return  # The child already recorded the attempt with its own start time.
        checks_blocked = result.get("status") in {
            "checks_failed", "checks_pending", "checks_unavailable",
            "not_promoted",
            "staged",
        }
        failed = checks_blocked or result.get("status") in {
            "error", "failed", "validation_error", "invalid_geometry", "timeout",
        }
        if not result and exception is not None:
            failed = not isinstance(exception, SystemExit) or exception.code not in (0, None)
        unavailable = (
            result.get("status") == "success" and result.get("version")
            and not result.get("viewer") and not result.get("sketch_only")
        )
        if failed or unavailable:
            try:
                from agentcad.project_viewer import record_failure
                attempt_status = result["status"] if checks_blocked else (
                    "failed" if failed else "preview_unavailable"
                )
                record_failure(root, result.get("label") or "unlabeled",
                               attempt_status,
                               started_ns=ctx.meta["viewer_started_ns"])
            except Exception:
                pass  # Optional UI state must never replace the command result.

    def _log_session(self, ctx, captured):
        if os.environ.get("AGENTCAD_NO_LOG") or ctx.meta.get("project_error") or ctx.meta.get("project_dry_run"):
            return
        if os.environ.get("_AGENTCAD_DAEMON_CHILD") == "1":
            # A daemon-routed command. The client that sent it logs the
            # command once, with its own argv and the final ``via: daemon``
            # result. The daemon's ``sys.argv`` belongs to whatever started
            # the daemon, not to this request.
            return
        # Find the subcommand name and args
        cmd_name = ctx.invoked_subcommand
        if not cmd_name or cmd_name in ("feedback", "subscribe", "cloud", "account", "changes"):
            return
        if ctx.meta.get("working_viewer_status"):
            return
        if cmd_name == "check-spec" and not ctx.meta.get("experimental_check_completion", False) and ctx.meta.get("experimental_revision_read"):
            return
        if cmd_name == "promote" and ctx.meta.get("experimental_promotion_status"):
            return
        # Parse the last JSON output (commands may echo multiple things)
        result = {}
        for line in reversed(captured):
            try:
                result = json.loads(line)
                break
            except (json.JSONDecodeError, TypeError):
                continue
        # Eager help/argument parsing can exit before --build-dir is applied.
        # With no command result, do not create state in an unselected root.
        if not result:
            return
        # The first argument is the subcommand already recorded as cmd_name.
        args = ctx.meta.get("invocation_argv", [])[1:]
        try:
            logger = SessionLogger(get_project().build_root)
            logger.log(cmd_name, {"argv": args}, result)
        except Exception:
            pass  # Never let logging break the CLI


@click.group(
    cls=_LoggingGroup,
    epilog=_GUIDE_TEMPLATE,  # Replaced by format_epilog at render time.
    context_settings=dict(max_content_width=120),
)
def cli():
    """agentcad — CLI CAD tool for AI agents. Command results are JSON."""


cli.add_command(account)
cli.add_command(context)
cli.add_command(check_spec)
cli.add_command(changes)
cli.add_command(cloud)
cli.add_command(daemon)
cli.add_command(diff)
cli.add_command(docs)
cli.add_command(export_cmd)
cli.add_command(feedback)
cli.add_command(import_cmd)
cli.add_command(init)
cli.add_command(instructions)
cli.add_command(inspect_cmd)
cli.add_command(measure)
cli.add_command(parts_cmd)
cli.add_command(render)
cli.add_command(recover)
cli.add_command(promote)
cli.add_command(review_cmd)
cli.add_command(run)
cli.add_command(skill)
cli.add_command(subscribe)
cli.add_command(view)
cli.add_command(viewer)


if __name__ == "__main__":
    # Allow `python -m agentcad.cli ...`; without this the module imports
    # and exits silently. See also agentcad/__main__.py for `python -m agentcad`.
    raise SystemExit(cli())
