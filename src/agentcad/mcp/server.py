"""agentcad MCP server — exposes CLI commands as MCP tools."""

import asyncio
import json
import os
import sys
import traceback
from pathlib import Path
import base64
import hashlib
import shlex
from typing import Any, Literal

from click.testing import CliRunner
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations, CallToolResult, ImageContent, TextContent

from agentcad.cli import cli
from agentcad.cloud import CloudError, cloud_call
from agentcad.mcp import image_ui

_CLOSED_LOCAL_TOOLS = frozenset({
    "render",
    "deliver_image",
    "import_cad",
    "inspect",
    "run",
    "run_status",
    "promote",
    "changes_list",
    "changes_show",
    "changes_compare",
    "changes_restore",
    "changes_repair",
    "viewer",
    "view",
    "review_list",
    "review_show",
    "review_comment",
    "review_reply",
    "review_mark_addressed",
    "review_resolve",
    "review_reopen",
    "feedback",
})


class AgentCADMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            if "experimental_geometry_search" in tool.inputSchema.get("properties", {}):
                tool.inputSchema["properties"]["experimental_geometry_search"]["description"] = "Explicit per-call WIP opt-in for exact geometry queries, retained pages and candidate-manifest retrieval; default false."
            if "experimental_inspect" in tool.inputSchema.get("properties", {}):
                tool.inputSchema["properties"]["experimental_inspect"]["description"] = "Deprecated compatibility input; ignored. Milestone 2 import and Inspect features are available without opt-in."
                tool.inputSchema["properties"]["experimental_inspect"]["deprecated"] = True
            if "experimental_changes" in tool.inputSchema.get("properties", {}):
                tool.inputSchema["properties"]["experimental_changes"]["description"] = (
                    "Explicit per-call WIP opt-in. Must be true for retained changes, declared checks, stage, promote and authored-run retry/status; default false."
                )
                tool.description += "\nWIP change workflows require experimental_changes=true on every call; ordinary CAD calls default to false."
            if tool.name.startswith("cloud_") or tool.name in _CLOSED_LOCAL_TOOLS:
                tool.inputSchema["additionalProperties"] = False
        return tools

    async def call_tool(self, name, arguments):
        if arguments and "experimental_geometry_search" in arguments and type(arguments["experimental_geometry_search"]) is not bool:
            raise ValueError(f"Invalid {name} arguments: experimental_geometry_search must be a boolean.")
        if arguments and "experimental_inspect" in arguments and type(arguments["experimental_inspect"]) is not bool:
            raise ValueError(f"Invalid {name} arguments: experimental_inspect must be a boolean.")
        if arguments and "experimental_changes" in arguments and type(arguments["experimental_changes"]) is not bool:
            raise ValueError(f"Invalid {name} arguments: experimental_changes must be a boolean.")
        # FastMCP otherwise drops unknown arguments before calling a tool.
        # Closed tool contracts must reject unsupported options before work.
        if name.startswith("cloud_") or name in _CLOSED_LOCAL_TOOLS:
            import jsonschema

            tool = self._tool_manager.get_tool(name)
            if tool is not None:
                try:
                    jsonschema.validate(arguments, {**tool.parameters, "additionalProperties": False})
                except jsonschema.ValidationError:
                    message = ("Invalid cloud arguments. Use the tool's declared parameters; local-only options are unavailable."
                               if name.startswith("cloud_") else f"Invalid {name} arguments. Use the tool's declared parameters.")
                    raise ValueError(message) from None
        return await super().call_tool(name, arguments)


mcp = AgentCADMCP(name="agentcad", instructions=(
    "AgentCAD local and cloud CAD tools. Default runtime is build123d (CadQuery is explicit "
    "compatibility mode via runtime='cadquery'). Follow the five-stage workflow: "
    "Inspect -> Specify -> Build -> Validate -> Deliver. A successful command or accepted cloud "
    "job does not authorize delivery: verify valid geometry, delivery_readiness.ready, any "
    "spec.json verdict, and rendered views separately. Local tools run offline with no account; "
    "cloud_* tools target AgentCAD Cloud and never require users to paste API keys into chat. "
    "Live agent docs, setup chooser, and recipes: https://agentcad.dev/agents and "
    "https://agentcad.dev/llms.txt. "
    "Local inspect and render include an image viewer in MCP Apps-capable hosts. "
    "Use that attached viewer for human-visible images; do not replace it with Markdown file links. "
    "PNG attachments let the agent inspect images; a successful tool response does not prove human display. "
    "When a host cannot render the viewer and has a proven shared-file presentation path, "
    "local inspect(image=True) or render can explicitly pass delivery_dir from the "
    "current client's writable workspace when it shares the MCP filesystem. Never guess "
    "or remember another chat's directory. Retry saved PNG bytes with deliver_image and "
    "their hash. Use the returned delivered_path in the host's supported presentation; "
    "do not invent sandbox: URLs for Mac paths. Verify final links and inline display "
    "separately. Remote/cloud filesystems are not automatically shared."
))

_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
_WRITE_IDEMPOTENT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
_CLOUD_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
_CLOUD_WRITE_IDEMPOTENT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
_CLOUD_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
_CLOUD_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)


@mcp.resource(image_ui.URI, name="AgentCAD inspection and render images", mime_type=image_ui.MIME_TYPE,
              meta={'ui': {'prefersBorder': True, 'csp': {'connectDomains': [], 'resourceDomains': []}},
                    'openai/widgetDescription': 'Saved AgentCAD inspection images or rendered views, with view selection and fit or actual-size viewing.'})
def image_viewer() -> str:
    """Self-contained viewer; image bytes arrive with the tool result, not URLs."""
    return image_ui.html()


async def _cloud_tool(operation, **kwargs):
    if operation in {"run", "import_step", "check_spec", "download", "stage", "change_download"}:
        # Local tools temporarily chdir on this event loop. Freeze the caller's
        # base directory before yielding so a worker cannot use that temporary cwd.
        try:
            kwargs["cwd"] = str(Path(kwargs.get("cwd") or Path.cwd()).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            error = CloudError("invalid_directory", "cwd must resolve to a local directory.")
            return {**error.payload(operation), "_exit_code": 1}
    # HTTP requests, polling sleeps, and local file I/O must not block MCP's
    # event loop: discovery, pings, and cancellation still need to be served.
    result = await asyncio.to_thread(cloud_call, operation, client_mode="local_mcp", **kwargs)
    return {**result, "_exit_code": 1 if result.get("status") in {"error", "failed"} else 0}


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_create_project(name: str, runtime: Literal["build123d", "cadquery"] = "build123d") -> dict:
    """Create an account-owned cloud project. Runtime is build123d or cadquery.

    Requires AGENTCAD_API_URL, AGENTCAD_KEY_ID, AGENTCAD_KEY_SECRET in the server
    process environment. A lost response may still have created the project;
    check cloud_projects before creating another one.
    """
    return await _cloud_tool("create_project", name=name, runtime=runtime)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_projects() -> dict:
    """List cloud projects owned by the configured API account."""
    return await _cloud_tool("projects")


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_billing_prices() -> dict:
    """Read the compute rate, minimum, and maximum charge before submitting a job."""
    return await _cloud_tool("billing_prices")


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_billing() -> dict:
    """Read promotional/paid cloud credits and reservations in USD. Does not start payment."""
    return await _cloud_tool("billing")


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_billing_statement(limit: int = 50, before: str | None = None) -> dict:
    """Read credit and usage ledger entries. Use returned next_cursor as before. No payment action."""
    return await _cloud_tool("billing_statement", limit=limit, before=before)


@mcp.tool(annotations=_CLOUD_WRITE_IDEMPOTENT)
async def cloud_billing_top_up(amount_usd: str, idempotency_key: str, accepted_credit_terms_version: str, test_mode: bool = False) -> dict:
    """Create a Stripe Checkout link after the owner agrees the amount and prepaid credit terms (https://agentcad.dev/terms/credits). Save/reuse the request key. Defaults to live mode; pass test_mode=True only for test checkouts."""
    return await _cloud_tool("billing_top_up", amount_usd=amount_usd, idempotency_key=idempotency_key, accepted_credit_terms_version=accepted_credit_terms_version, test_mode=test_mode)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_billing_top_up_status(top_up_id: str, test_mode: bool = False) -> dict:
    """Read Stripe checkout confirmation and credited USD. A return URL is not proof of payment. Defaults to live mode."""
    return await _cloud_tool("billing_top_up_status", top_up_id=top_up_id, test_mode=test_mode)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_retention() -> dict:
    """Read account retention and daily deletion status."""
    return await _cloud_tool("retention")


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_retention_preview(delete_after_seconds: Literal[3600, 86400, 604800, 2592000] | None) -> dict:
    """Preview an account-wide policy. Null means Keep. Obtain owner confirmation before applying deletion."""
    return await _cloud_tool("retention_preview", delete_after_seconds=delete_after_seconds)


@mcp.tool(annotations=_CLOUD_DESTRUCTIVE)
async def cloud_retention_set(delete_after_seconds: Literal[3600, 86400, 604800, 2592000] | None,
                              expected_revision: int, confirmation: str) -> dict:
    """Apply the exact owner-approved preview. Existing files are affected; expiration is irreversible."""
    return await _cloud_tool("retention_set", delete_after_seconds=delete_after_seconds,
                             expected_revision=expected_revision, confirmation=confirmation)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_activity(limit: int = 25, cursor: str | None = None) -> dict:
    """Read account-owned cloud job activity, newest first. Use next_cursor for another page, limit 1–100."""
    return await _cloud_tool("activity", limit=limit, cursor=cursor)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_project(project: str) -> dict:
    """Read a returned cloud project ID and its version count."""
    return await _cloud_tool("project", project=project)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_run(project: str, script: str, label: str, cwd: str | None = None, idempotency_key: str | None = None,
                    export_glb: bool = False) -> dict:
    """Upload one explicit UTF-8 .py CAD script (at most 256 KiB) to a cloud project.

    Returns a job immediately. Call cloud_job with the returned project/job IDs.
    Keep idempotency_key for an identical retry after a lost response; never
    resubmit a running job. Edit the local script and use a new key/label for a
    new version. Only this file is uploaded, not its folder or dependencies.
    cwd resolves the local file; no local AgentCAD project is required.
    Labels allow 1 to 64 ASCII letters/digits/spaces/_/-, start with a letter,
    and cannot end with a space. Preserve the exact label for retries.
    Set export_glb=True for a part-aware GLB generated during the build.
    Inspect cloud_job.mesh_exports; download using the build job and kind='glb'.
    """
    return await _cloud_tool("run", project=project, script=script, label=label, cwd=cwd, idempotency_key=idempotency_key, export_glb=export_glb)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_import(project: str, file: str, cwd: str | None = None, idempotency_key: str | None = None) -> dict:
    """Upload one explicit .step/.stp file (at most 20 MiB) to a cloud project.

    Returns a job immediately. Poll cloud_job; preserve the retry key for an
    identical lost-response retry. cwd resolves this one local file.
    """
    return await _cloud_tool("import_step", project=project, file=file, cwd=cwd, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_measure(project: str, version: int) -> dict:
    """Read stored cloud-version measurements using returned project/version IDs.

    Read metrics.is_valid separately from spec pass/fail and human acceptance.
    """
    return await _cloud_tool("measure", project=project, version=version)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_inspect(project: str, version: int, ids: bool = False, summary: bool = False, limit: int = 100,
                  validate_only: bool = False, idempotency_key: str | None = None) -> dict:
    """Inspect a stored cloud version; returns a job to poll with cloud_job.

    limit is 1..1000. validate_only cannot combine with ids/summary. Completed
    inspection and geometry_valid are separate; invalid geometry can be inspected.
    """
    return await _cloud_tool("inspect", project=project, version=version, ids=ids, summary=summary, limit=limit,
                       validate_only=validate_only, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_check_spec(project: str, version: int, spec_file: str, cwd: str | None = None, idempotency_key: str | None = None) -> dict:
    """Upload one explicit JSON spec (at most 256 KiB); returns a verification job.

    Poll cloud_job. Supported solid/shell counts and cylinder checks can pass or
    fail; unsupported requirements remain listed and passed can be null. Job
    completion, geometry_valid, and passed are separate. cwd resolves spec_file.
    """
    return await _cloud_tool("check_spec", project=project, version=version, spec_file=spec_file, cwd=cwd, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_render(project: str, version: int, idempotency_key: str | None = None) -> dict:
    """Request the fixed 800x600 isometric PNG of a cloud version; returns a job.

    Poll cloud_job then use cloud_download(kind='render', job=ID) to open the
    picture locally. Rendering does not establish geometry validity or approval.
    """
    return await _cloud_tool("render", project=project, version=version, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_diff(project: str, from_version: int, to_version: int, idempotency_key: str | None = None) -> dict:
    """Compare two stored versions in one cloud project; returns a job.

    Poll cloud_job for metric changes and comparison_3d. Preserve its exact or
    approximate method, error estimates, and unavailable/timeout states. An
    unavailable comparison does not establish unchanged geometry. Files are
    compared in their stored positions, without alignment or an interactive viewer.
    """
    return await _cloud_tool("diff", project=project, from_version=from_version, to_version=to_version, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_job(project: str, job: str, wait_seconds: int = 0, experimental_changes: bool = False) -> dict:
    """Read a cloud job and, when complete, its nested result or measurement.

    wait_seconds is 0..60. Queued/running means poll this same job again, not
    resubmit it. Job status is distinct from result.geometry_valid, result.passed,
    and result.comparison_3d.status. A failed job returns its reason.
    Staged jobs require experimental_changes=True on every poll and include
    retained change evidence when available. Passing candidates remain unaccepted.
    """
    return await _cloud_tool("job", project=project, job=job, wait_seconds=wait_seconds, experimental_changes=experimental_changes)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_export(project: str, version: int, formats: list[Literal["stl", "obj", "glb"]],
                       idempotency_key: str | None = None) -> dict:
    """Export a saved cloud version to whole-model meshes without rebuilding CAD.

    Supply 1..3 unique formats. Poll cloud_job, then read result.mesh_validation
    separately from job completion and geometry_valid. Use cloud_download with
    that export job and kind='stl', 'obj', or 'glb'. Limits: 32 MiB per file,
    64 MiB total. No component selector or source metadata preservation.
    """
    return await _cloud_tool("export", project=project, version=version, formats=formats, idempotency_key=idempotency_key)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_download(project: str, destination: str, job: str | None = None, kind: Literal["step", "render", "report", "stl", "obj", "glb"] = "step",
                   version: int | None = None, path: str | None = None, cwd: str | None = None, overwrite: bool = False) -> dict:
    """Download a private STEP, PNG, JSON report, or exported mesh to a local file.

    Use job plus kind='step'/'render'/'report', OR a returned version/path STEP
    artifact reference. Mesh kinds stl/obj/glb require the export job ID and
    have a 32 MiB limit. Pass project IDs and relative paths, not URLs.
    cwd resolves destination. Existing files are preserved unless overwrite=True.
    Returns byte count and SHA-256; interrupted downloads leave no partial file.
    """
    return await _cloud_tool("download", project=project, destination=destination, job=job, kind=kind,
                       version=version, path=path, cwd=cwd, overwrite=overwrite)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_stage(project: str, script: str, label: str, idempotency_key: str,
                      requirements_file: str | None = None, experimental_changes: bool = False,
                      cwd: str | None = None) -> dict:
    """WIP: upload one local Python file into a retained staged attempt, not accepted history.

    Save idempotency_key first; identical retries do not rerun terminal CAD. Optional
    requirements_file contains declared checks (not version-level check-spec JSON).
    Omission inherits the selected policy. Poll cloud_job with experimental_changes=True.
    Job succeeded only means assessment finished; read change.receipt and execution_status.
    Passing means eligible, not accepted. No hosted promotion is available yet.
    """
    return await _cloud_tool("stage", project=project, script=script, label=label,
                             idempotency_key=idempotency_key, requirements_file=requirements_file,
                             experimental_changes=experimental_changes, cwd=cwd)


@mcp.tool(annotations=_CLOUD_READ)
async def cloud_change(project: str, revision: str, experimental_changes: bool = False) -> dict:
    """WIP: read exact retained checks, source and geometry references, including incomplete attempts.

    Missing geometry stays absent; accepted geometry is never substituted.
    """
    return await _cloud_tool("change", project=project, revision=revision, experimental_changes=experimental_changes)


@mcp.tool(annotations=_CLOUD_WRITE)
async def cloud_change_download(project: str, revision: str, destination: str,
                                kind: Literal["step", "source"] = "step",
                                experimental_changes: bool = False, overwrite: bool = False,
                                cwd: str | None = None) -> dict:
    """WIP: save exact diagnostic STEP or source to an explicit local file.

    Verify saved size/hash before publishing; preserve existing files unless overwrite=True.
    These are candidate diagnostics, not accepted deliverables. Missing artifacts fail explicitly.
    """
    return await _cloud_tool("change_download", project=project, revision=revision,
                             destination=destination, kind=kind, experimental_changes=experimental_changes,
                             overwrite=overwrite, cwd=cwd)


def isolate_protocol_stdout() -> None:
    """Move the stdio JSON-RPC stream off fd 1 before the transport starts.

    CAD scripts, child processes, and OCCT can write to fd 1 directly, and
    ``agentcad run`` briefly redirects fd 1 to capture script output. Neither
    may touch the protocol stream, so the transport gets a private duplicate
    of the original stdout (via ``sys.stdout``, which it wraps at startup)
    and fd 1 is pointed at stderr for everything else.
    """
    sys.stdout.flush()
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = open(protocol_fd, "w", encoding="utf-8", buffering=1)


def _format_result(
    output: str,
    exit_code: int,
    exception: BaseException | None = None,
    stderr: str = "",
) -> dict:
    """Build the MCP response dict from a Click invocation's stdout.

    Normal commands print JSON on stdout, which we pass through; progress
    heartbeats live on stderr and must not be parsed with it. When Click
    *catches* an unexpected exception (``exception`` is non-None), the output
    is often empty — previously this collapsed to ``{"message": "No output"}``,
    hiding the traceback and leaving callers (notably on Windows) with no way
    to diagnose the failure. We surface the exception type, message, and
    traceback in that case instead, falling back to stderr for context.
    """
    try:
        return {**json.loads(output), "_exit_code": exit_code}
    except (json.JSONDecodeError, TypeError):
        pass

    message = output.strip() if output else ""
    if not message and stderr:
        message = stderr.strip()
    if exception is not None:
        tb = "".join(traceback.format_exception(
            type(exception), exception, exception.__traceback__
        )).strip()
        message = f"{message}\n{tb}".strip() if message else tb

    return {
        "status": "error",
        "message": message or "No output",
        "exit_code": exit_code,
        "_exit_code": exit_code,
    }


def _build_args(args: list[str], build_dir: str | None) -> list[str]:
    return [*args, "--build-dir", build_dir] if build_dir is not None else args


def _review_args(subargs: list[str], build_dir: str | None) -> list[str]:
    prefix = ["review", "--build-dir", build_dir] if build_dir is not None else ["review"]
    return [*prefix, *subargs]


def _experimental(args, experimental_changes):
    return [*args, "--experimental-changes"] if experimental_changes else args


def _invoke(args: list[str], cwd: str | None = None, *, input: str | None = None) -> dict:
    """Invoke an agentcad CLI command and return parsed JSON response."""
    runner = CliRunner()
    env = {"AGENTCAD_DAEMON": "1"}

    old_cwd = os.getcwd()
    try:
        if cwd:
            os.chdir(cwd)
        result = runner.invoke(cli, args, env=env, input=input)
    finally:
        os.chdir(old_cwd)

    # result.output merges stdout and stderr heartbeats; the JSON contract
    # is stdout only (the daemon reads it the same way).
    return _format_result(
        result.stdout, result.exit_code, result.exception, stderr=result.stderr,
    )


def _with_region_map_image(result, *, cwd):
    """Attach a saved region map PNG; its bytes must match png_sha256."""
    image = result.get("image") or {}
    if image.get("status") != "success":
        return result
    path = Path(image["png"])
    if not path.is_absolute():
        path = Path(result.get("project_root") or cwd or ".") / path
    try:
        png = path.read_bytes()
        if hashlib.sha256(png).hexdigest() != image["png_sha256"]:
            raise ValueError("The region map PNG changed before attachment; retry the inspect call.")
    except (OSError, ValueError) as exc:
        return {**result, "status": "error", "error_kind": "image_unavailable",
                "image": {**image, "status": "failed", "message": str(exc)},
                "suggestion": "Retry the inspect call; the region records and selectors above are still usable."}
    attachment = ImageContent(type="image", mimeType="image/png", data=base64.b64encode(png).decode("ascii"))
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(result)), attachment],
                          structuredContent=result)


@mcp.tool(annotations=_CLOUD_WRITE)
async def feedback(message: str | None = None, report: str | None = None,
                   local_only: bool = False, send: bool = False, diagnostics: bool = False,
                   reviewed_payload: dict | None = None, max_entries: int = 10,
                   build_dir: str | None = None, cwd: str | None = None) -> dict:
    """Record local feedback; no input returns guided questions/template without sending.

    Brief messages upload automatically ONLY if the human enabled sharing for
    this build root in the viewer. Payload: observation and AgentCAD version;
    no command history, paths or runtime bundle. Avoid private design details.
    Agents must never enable sharing for the human. local_only suppresses upload.
    report accepts complete report text without a client-side file; stays local
    unless send=True. send=True is only for a human-requested one-off submission
    and never changes future sharing. Supply message OR report.

    diagnostics=True prepares/displays the COMPLETE local diagnostic payload;
    it never uploads. Have the human review all fields and exclude/redact them.
    Only with explicit human authorization, pass the reviewed JSON object in
    reviewed_payload with send=True; exactly that object uploads, no additions.
    Receipts distinguish local storage, upload failure (partial), remote storage
    and notification delivery. cwd/build_dir select the project as in CLI.
    """
    if reviewed_payload is not None and (message is not None or report is not None):
        return {"command": "feedback", "status": "error", "_exit_code": 2,
                "message": "Supply reviewed_payload alone with send=True."}
    args = ["feedback"]
    stdin = None
    if reviewed_payload is not None:
        args.extend(["--send-diagnostics", "-"])
        stdin = json.dumps(reviewed_payload)
    if report is not None:
        args.extend(["--file", "-"])
        stdin = report
    options = ["--max-entries", str(max_entries)]
    for enabled, flag in ((local_only, "--local-only"), (send, "--send"), (diagnostics, "--diagnostics")):
        if enabled:
            options.append(flag)
    if build_dir is not None:
        options.extend(["--build-dir", build_dir])
    if message is not None:
        args.extend(["--", message])
    return _invoke([args[0], *options, *args[1:]], cwd=cwd, input=stdin)


def _with_images(result, media, *, cwd, image_root=None, keep_core=False, full_response=False):
    """Attach only the images named by the response, checking bytes at delivery."""
    from agentcad.inspection_delivery import finalize_mcp

    def package(payload, attachments=()):
        # FastMCP pretty-prints bare dicts. Budgeted text must use the same
        # serialization we measured, even when no image blocks are attached.
        if (attachments or payload.get("delivery", {}).get("scope") == "complete_response"
                or payload.get("delivery", {}).get("scope") == "geometry_search"):
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload)), *attachments],
                                  structuredContent=payload)
        return payload

    result = finalize_mcp(result)
    if result.get("delivery", {}).get("scope") == "complete_response":
        report = result.get("inspection", result)
        media = report.get("media", []) if result["delivery"].get("budget_satisfied") else []
        image_root = report.get("inventory", {}).get("image_root")
    if not media:
        return package(result)
    attachments = []
    try:
        paths = []
        for item in media:
            path = Path(item["png"])
            if image_root is not None:
                path = Path(image_root) / path
            if not path.is_absolute():
                path = Path(cwd) / path
            paths.append(path.resolve())
        from agentcad.inspection_cache import cache_lease
        from agentcad.project import ProjectLayout
        layout = ProjectLayout(Path(result.get("project_root", cwd)), Path(result.get("build_root", cwd)))
        declared = result.get("inspection", result).get("retention") or result.get("image", {}).get("retention")
        with cache_lease(paths[0].parent.parent, layout=layout, protect=paths) as cache:
            cache.validate(paths, declared)
            for path, item in zip(paths, media):
                if result.get("operation") == "geometry_search":
                    cache.validate([path], item["retention"])
                png = path.read_bytes()
                if hashlib.sha256(png).hexdigest() != item["sha256"]:
                    raise ValueError("Image changed before attachment; retry the image request.")
                if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Inspection image is not a PNG; retry the image request.")
                attachments.append(ImageContent(type="image", mimeType="image/png", data=base64.b64encode(png).decode("ascii")))
    except (OSError, ValueError) as exc:
        if result.get("operation") == "geometry_search":
            from agentcad.inspection_delivery import estimate, RESERVE
            result = {**result, "media": [], "image_delivery": {
                "status": "failed", "attached": 0, "requested": len(media), "message": str(exc)[:160]}}
            audit = result["delivery"]
            audit.update(images_returned=0, images_omitted=len(media), estimated_image_tokens=0,
                         image_omission_reason="image_delivery_failed")
            for _ in range(4):
                audit["estimated_text_tokens"] = estimate(result)
            limit = audit["limits"]["text_tokens"]
            audit["budget_satisfied"] = limit is None or audit["estimated_text_tokens"] + RESERVE <= limit
            return package(result)
        if keep_core and result.get("core", {}).get("status") == "success":
            action = ["agentcad", "inspect", result["outputs"]["step"], "--report"]
            if full_response:
                action.append("--full-response")
            budget = result.get("inspection", {}).get("budget", {})
            for field, option in (("max_images", "--max-images"), ("text_tokens", "--text-budget")):
                if field in budget:
                    action.extend([option, str(budget[field])])
            if result.get("build_root"):
                action.extend(["--build-dir", result["build_root"]])
            from agentcad.inspection_delivery import append_options
            append_options(action, result.get("delivery", {}).get("requested"))
            return package(finalize_mcp({
                **result,
                "warnings": [*result.get("warnings", []), "CAD import succeeded; inspection images could not be attached."],
                "image_delivery": {"status": "failed", "attached": 0, "requested": len(media),
                                   "message": str(exc), "next_actions": [shlex.join(action)]},
            }, delivered=False))
        return package(finalize_mcp({**result, "status": "error", "_exit_code": 1,
                "image": {"status": "failed", "message": str(exc)}}, delivered=False))
    return package(result, attachments)


@mcp.tool(annotations=_WRITE)
def import_cad(
    file: str,
    cwd: str,
    label: str | None = None,
    initialize: bool = False,
    runtime: Literal["build123d", "cadquery"] | None = None,
    validation_profile: Literal["deliverable", "kernel"] = "deliverable",
    view: bool = True,
    diff: bool = True,
    report: bool | None = None,
    report_images: bool | None = None,
    max_images: int = 9,
    text_budget: int = 2000,
    build_dir: str | None = None,
    idempotency_key: str | None = None,
    checks_file: str | None = None,
    defer_checks: bool = False,
    stage: bool = False,
    experimental_changes: bool = False,
    inspection_background: bool = False,
    inspection_wait_timeout: float | None = None,
    context_window: int | None = None,
    response_budget: int | None = None,
    response_text_budget: int | None = None,
    image_budget: int | None = None,
    vision_profile: dict[str, Any] | None = None,
    full_response: bool = False,
    experimental_inspect: bool = False,
) -> Any:
    """Import a local STEP/STP/BREP baseline with inspection images and measured IDs.

    file and cwd refer to the MCP execution filesystem. No cloud account is
    needed; cloud_import uploads to a hosted project instead. initialize=True
    maps to CLI --init and can create the selected project/build root. New
    projects default to build123d; runtime only pins a newly initialized project.

    Inspection is available by default; experimental_inspect is a deprecated,
    ignored compatibility input. report/report_images=None use the defaults.
    Complete CLI JSON is limited to 2000 estimated text tokens, including
    import/job metadata, with nested inspection, a delivery audit and full saved
    response_snapshot retrieval. Includes quality, dimensions, saved inventories
    and up to nine actual PNG image blocks (overall + up to four part/four raw
    face-edge samples). Images and selectors name the same version-local IDs.
    Named design-feature recognition is not available. Artifacts and edit.py
    remain on the execution filesystem; use returned paths with inspect/run.

    report=False omits inline inspection and attachments but retains the saved
    bundle. report_images=False skips inspection media while keeping the report;
    max_images (0..9) caps media. Neither disables legacy preview artifacts.
    text_budget separately bounds report preparation (default 2000 estimated
    tokens). Unknown context uses the whole-text fallback and image caps;
    image-token cost is unknown. full_response=True skips whole-response
    compaction and retains complete command fields, but report preparation
    limits still apply. Do not combine full_response with caller budgets. view/diff
    match CLI defaults; set view=False for no browser handoff. build_dir selects
    the artifact/history root, relative to the project root. Attachment failure
    preserves successful core import and returns explicit image_delivery status.

    Keep idempotency_key and identical source/options to retry a lost response
    without another version. Keys are scoped to the selected build root. A busy
    retry reports in_progress; interruption recovers committed CAD or explicitly
    reports stopped pre-commit work. It does not restart optional analysis.
    Replay actions target the caller directory; inline report/media may shrink
    to respect text_budget after formatting. Saved analysis and IDs stay fixed.
    Explicit checks JSON content and defer_checks must match on retries too.
    inspection_background returns a durable inspection_job while its worker
    continues. inspection_wait_timeout only limits waiting for inspection;
    core import and legacy previews still complete. Neither changes retry
    identity. Retry responses describe the original wait; use the returned
    inspect job actions for current status, wait, resume or cancellation.

    Optional context_window derives a 5% combined delivery target; response_budget
    overrides it. response_text_budget bounds the complete JSON, including import
    metadata/jobs. image_budget bounds selected image tokens. Supply vision_profile
    as {"name":"host", "tokens_per_image":1000}, a caller estimate per 1024-square
    sheet. Constrained images without a profile become references only. delivery
    reports actual estimates/omissions and budget_satisfied; an impossible budget
    preserves core success and provides a full response_snapshot retrieval action.
    These controls change delivery only and are excluded from import retry identity.
    Full response snapshots expire after 30 days and may be evicted earlier under
    the default 64 MiB per-build-root quota. Configure [inspection.snapshots] in
    agentcad.toml; references report retention/expiry. This never evicts geometry,
    IDs, import retry evidence or job checkpoints. An oversized snapshot reports
    delivery.status=resource_limit while preserving the import outcome.
    Reports/images and completed job results share a separate 30-day/512 MiB
    cache per build root, configured under [inspection.cache]. Resumable job
    checkpoints are protected; a resource_limit job has stopped. Raise the
    quota and use its resume action. retention states expiry/protected bytes.

    checks_file maps to CLI --checks, including on initialize=True imports.
    Requirements are inherited when omitted; changing them requires actor and
    rationale in the checks JSON. defer_checks maps to --defer-checks: retain
    geometry with pending checks without advancing current. Failed checks also
    leave current unchanged; check_spec(file=revision_id, complete=True) settles
    still-current automatic acceptance after recording deferred evidence.
    Superseded automatic intent stays cancelled, even after selection back.
    stage=True saves a checked candidate without accepting it, including when
    checks pass. Inspect it with view(file=revision_id), then explicitly promote
    it using a caller-known idempotency key. Staging prepares source/STEP/checks;
    optional inspection media can be prepared later with inspect.
    """
    args = _experimental(["import", file], experimental_changes)
    if experimental_inspect:
        args.append("--experimental-inspect")
    if report is True:
        args.append("--report")
    if report_images is True:
        args.append("--inspection-image")
    if full_response:
        args.append("--full-response")
    if idempotency_key is not None:
        args.extend(["--idempotency-key", idempotency_key])
    if label is not None:
        args.extend(["--label", label])
    if initialize:
        args.append("--init")
    if runtime is not None:
        args.extend(["--runtime", runtime])
    args.extend(["--validation-profile", validation_profile])
    if not view:
        args.append("--no-view")
    if not diff:
        args.append("--no-diff")
    if report is False:
        args.append("--no-report")
    if report_images is False:
        args.append("--no-inspection-image")
    if max_images != 9:
        args.extend(["--max-images", str(max_images)])
    if text_budget != 2000:
        args.extend(["--text-budget", str(text_budget)])
    if checks_file is not None:
        args.extend(["--checks", checks_file])
    if defer_checks:
        args.append("--defer-checks")
    if stage:
        args.append("--stage")
    if inspection_background:
        args.append("--inspection-background")
    if inspection_wait_timeout is not None:
        args.extend(["--inspection-wait-timeout", str(inspection_wait_timeout)])
    from agentcad.inspection_delivery import append_options
    append_options(args, dict(context_window=context_window, response_budget=response_budget,
                             response_text_budget=response_text_budget, image_budget=image_budget, vision_profile=vision_profile))
    result = _invoke(_build_args(args, build_dir), cwd=cwd)
    inspection = result.get("inspection", {})
    return _with_images(result, inspection.get("media", []), cwd=cwd,
                        image_root=inspection.get("inventory", {}).get("image_root"), keep_core=True,
                        full_response=full_response)


@mcp.tool(annotations=_WRITE)
def run(
    script: str,
    cwd: str,
    output: str | None = None,
    render: str | None = None,
    export: str | None = None,
    preview: bool = True,
    params: str | None = None,
    dry_run: bool = False,
    diff: bool = True,
    view: bool = True,
    build_dir: str | None = None,
    checks_file: str | None = None,
    defer_checks: bool = False,
    stage: bool = False,
    idempotency_key: str | None = None,
    experimental_inspect: bool = False,
    experimental_changes: bool = False,
) -> dict:
    """Execute a build123d script and produce a versioned STEP file with metrics.

    New projects use build123d. Existing CadQuery compatibility projects follow
    the runtime pinned in their agentcad.json.
    Saved STEP versions issue typed geometry IDs by default.
    Use inspect with report=True or entity_id to inspect the result without re-importing.
    Reports/images are prepared on request; dry runs do not issue IDs.
    Check delivery_readiness before handing off the STEP: command success can
    include incomplete geometry validation. ready requires every deliverable
    gate to pass; it does not establish task intent or edit preservation.

    show_regions(sketch_regions(...)) in the script adds labeled region map
    PNGs under `regions`; a script with only show_regions() is a sketch-only
    run (sketch_only: true, no STEP, current unchanged). Read a saved map
    later with inspect(file=<regions.<map>.json>, entity_id="region_vN_MAP_I",
    image=True): no rerun, no new version.

    Args:
        script: Path to the Python CAD script.
        cwd: Source project directory (or a subdirectory).
        output: Label for this version. Required unless dry_run is True.
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Initialize this root first.
        render: Comma-separated views to render (front,right,top,iso,all).
        export: Comma-separated mesh formats (stl, glb, obj, 3mf). 3MF here
            contains geometry. Use export with bambu_presets for a Bambu project.
        preview: Render a quick 256x256 iso preview. Default True — pass False to suppress.
        params: Parameter overrides as key=value,key=value.
        dry_run: Compute metrics without creating a version.
        stage: Save and check a candidate without accepting it. Open the saved
            revision with view, then use promote to accept exact saved bytes.
            Render/export diagnostics separately from change.geometry.
        idempotency_key: Save before sending. Identical source/options replay the
            original result without execution. Edits need a new key. Use
            run_status with only key/cwd/build_dir after source changes/removal.
        checks_file: Optional JSON dimension/preservation requirements. Repairs
            inherit the selected policy when omitted. See docs check-spec.
        defer_checks: Retain pending declared checks instead of evaluating them
            now. Complete with check_spec(revision_id, complete=True); completion
            accepts a still-current normal-run intent if checks pass. Staged or
            superseded work stays unaccepted; reads never change current.
        diff: Compare automatically with the prior successful version. Pass
            False to skip it; explicit diff remains available.
        view: Open or reuse the live project viewer. Share project_viewer.url
            with the human for automatic updates; viewer is a fixed snapshot.
            Pass False with preview=False
            and diff=False to also bypass viewer generation on the core-only
            fast path.
    """
    args = _experimental(["run", script], experimental_changes)
    if experimental_inspect:
        args.append("--experimental-inspect")
    if output is not None:
        args.extend(["--label", output])
    if render:
        args.extend(["--render", render])
    if export:
        args.extend(["--export", export])
    if not preview:
        args.append("--no-preview")
    if not diff:
        args.append("--no-diff")
    if not view:
        args.append("--no-view")
    if params:
        args.extend(["--params", params])
    if dry_run:
        args.append("--dry-run")
    if checks_file:
        args.extend(["--checks", checks_file])
    if defer_checks:
        args.append("--defer-checks")
    if stage:
        args.append("--stage")
    if idempotency_key is not None:
        args.extend(["--idempotency-key", idempotency_key])
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def run_status(idempotency_key: str, cwd: str, build_dir: str | None = None,
               experimental_inspect: bool = False, experimental_changes: bool = False) -> dict:
    """Read the original authored run by key without executing source or selecting work.

    Works after the working script is edited or removed. Returned artifacts and
    check results belong to the original run; they may differ from current work.
    In-progress or interrupted results never authorize an automatic second run.
    """
    args = _experimental(["run", "--idempotency-key", idempotency_key, "--status"], experimental_changes)
    if experimental_inspect:
        args.append("--experimental-inspect")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


def _workspace_images(references, delivery_dir, *, cwd):
    """Keep workspace copy failures separate from the CAD operation outcome."""
    from agentcad.image_delivery import ImageDeliveryError, deliver_png

    files = []
    for reference in references:
        source = reference['source_path']
        arguments = {'file': source, 'sha256': reference['sha256'],
                     'delivery_dir': delivery_dir, 'cwd': cwd}
        try:
            files.append({**reference, **deliver_png(source, reference['sha256'], delivery_dir)})
        except ImageDeliveryError as exc:
            files.append({**reference, 'status': 'failed', 'delivered_path': None,
                          'reason': exc.reason, 'message': str(exc),
                          'retry': {'tool': 'deliver_image', 'arguments': arguments}})
    successes = sum(row['status'] != 'failed' for row in files)
    return {'status': ('no_images' if not files else 'copied' if successes == len(files)
                       else 'partial' if successes else 'failed'),
            'directory': delivery_dir, 'files': files,
            'display_status': 'not_verified',
            'presentation': 'Use the delivered_path with the client-supported file presentation. Copied bytes do not establish that a link opens or displays inline. Do not invent a sandbox: URI for a Mac filesystem path.'}


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def deliver_image(file: str, sha256: str, delivery_dir: str, cwd: str) -> dict:
    """Deliver an existing saved PNG to the current chat's shared workspace.

    Retry this tool with the same file and SHA-256 after a copy failure, or to
    show an image again. It performs no CAD work or image regeneration. Source
    bytes must still exist and match sha256; expired Inspect artifacts fail.
    file is an absolute returned image path, or relative to cwd. delivery_dir
    must be an existing absolute directory supplied by the client for THIS
    chat and writable on the MCP server filesystem. The agent passes it as an
    explicit argument; no automatic host injection or remembered path exists.
    Deterministic filenames reuse verified copies without overwriting files.
    Returns source_path, delivered_path, hash and copy outcome. The host must
    separately verify that the final link opens; inline display is another
    check. Never fabricate a sandbox: URL for a local Mac path. Remote/client
    filesystems are not automatically shared. Import/cloud tools are unchanged.
    """
    source = str(Path(os.path.abspath(Path(cwd) / file)))
    reference = {'source_path': source, 'sha256': sha256, 'mime_type': 'image/png'}
    delivery = _workspace_images([reference], delivery_dir, cwd=cwd)
    failed = delivery['status'] == 'failed'
    return {'command': 'deliver_image', 'status': 'error' if failed else 'success',
            'workspace_delivery': delivery, '_exit_code': 1 if failed else 0}


@mcp.tool(meta=image_ui.TOOL_META, annotations=_WRITE_IDEMPOTENT)
def render(
    step_file: str,
    view: str,
    cwd: str,
    zoom: float | None = None,
    name: str | None = None,
    focus: str | None = None,
    no_fit: bool = False,
    build_dir: str | None = None,
    highlight: str | None = None,
    section: str | None = None,
    section_flip: bool = False,
    delivery_dir: str | None = None,
) -> dict:
    """Render PNG views (including OCCT B-rep cutaway sections and underside views) of an existing STEP file.

    MCP Apps-capable clients receive a viewer for the saved views automatically.
    Use the attached viewer for the human; do not fabricate Markdown image URLs.

    When a user questions whether a part is hollow or open, pass section (e.g.
    section='x' or section='x=0') with view='iso,bottom,lower_iso' to produce
    physically exact B-rep cutaway PNGs with highlighted cut caps plus saved-
    geometry cavity_evidence without altering the saved STEP model.

    Args:
        step_file: Path to the STEP file.
        view: View spec (front,back,left,right,top,bottom,iso,lower_iso,all or custom angle az:el).
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
        zoom: Zoom factor.
        name: Output name label.
        focus: Camera focus point as x,y,z.
        no_fit: Skip FitAll (requires focus).
        highlight: Use "validation" to mark failing edges/vertices in red and return the report.
        section: Optional B-rep cutaway plane spec X|Y|Z[=OFFSET_MM] (defaults to
            bounding-box midpoint; leading '-' flips the kept half-space, e.g. 'x', 'x=0', '-y=10').
        section_flip: Flip the kept half-space of section (keep coord >= offset instead of <= offset).
        delivery_dir: Optional existing absolute workspace supplied by the client
            for the current chat, shared with this local MCP process. Copies
            each finished PNG and returns both paths and hashes. The agent
            passes this explicitly; no host injection or directory discovery.
            Copy status does not establish final-link or inline display success.
            Retry existing image_artifacts with deliver_image, without rendering
            again. Do not invent sandbox: URLs for Mac filesystem paths.
    """
    args = ["render", step_file, "--view", view]
    if highlight is not None:
        args.extend(["--highlight", highlight])
    if section is not None:
        args.extend(["--section", section])
    if section_flip:
        args.append("--section-flip")
    if zoom is not None:
        args.extend(["--zoom", str(zoom)])
    if name:
        args.extend(["--name", name])
    if focus:
        args.extend(["--focus", focus])
    if no_fit:
        args.append("--no-fit")
    result = _invoke(_build_args(args, build_dir), cwd=cwd)
    if result.get('status') == 'success' and result.get('renders'):
        from agentcad.image_delivery import ImageDeliveryError, image_reference

        references, failures = [], []
        for name, path in result['renders'].items():
            source = str(Path(os.path.abspath(Path(cwd) / path)))
            try:
                references.append({**image_reference(source), 'view': name})
            except ImageDeliveryError as exc:
                failures.append({'view': name, 'source_path': source, 'status': 'failed',
                                 'delivered_path': None, 'reason': exc.reason, 'message': str(exc)})
        result['image_artifacts'] = references
        if failures:
            result['image_artifact_errors'] = failures
        if delivery_dir is not None:
            delivery = _workspace_images(references, delivery_dir, cwd=cwd)
            if failures:
                delivery['files'].extend(failures)
                copied = any(row['status'] in {'copied', 'reused'} for row in delivery['files'])
                delivery['status'] = 'partial' if copied else 'failed'
            result['workspace_delivery'] = delivery
    if image_ui.supported(mcp):
        attachments, descriptors, errors = image_ui.render_attachments(result.get('image_artifacts', []))
        return image_ui.present(result, operation='render', attachments=attachments,
                                descriptors=descriptors, errors=[*result.get('image_artifact_errors', []), *errors])
    return result


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def export(
    step_file: str, formats: str, cwd: str, build_dir: str | None = None,
    bambu_presets: str | None = None, bambu_studio: str | None = None,
) -> dict:
    """Export a STEP file to mesh formats (stl, glb, obj, 3mf).

    Returns source CAD validation separately from mesh_validation per written
    format. Success means files were written; require that mesh's is_valid is
    true before handoff. Failed/unknown mesh checks retain files and warn.

    Standard 3MF contains model geometry. To create a MakerWorld print profile,
    import it into Bambu Studio and save the project, or supply bambu_presets
    to write the Bambu Studio project in outputs.bambu_3mf.

    Args:
        step_file: Path to the STEP file.
        formats: Comma-separated formats (stl, glb, obj, 3mf).
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
        bambu_presets: Directory with full Bambu Studio machine.json, process.json,
            and filament.json presets. Requires the 3mf format and Bambu Studio.
        bambu_studio: Optional path to the Bambu Studio CLI executable.
    """
    args = ["export", step_file, "--format", formats]
    if bambu_presets is not None:
        args.extend(["--bambu-presets", bambu_presets])
    if bambu_studio is not None:
        args.extend(["--bambu-studio", bambu_studio])
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def measure(
    file: str,
    cwd: str,
    features: bool = False,
    cylinders_only: bool = False,
    diameter: float | None = None,
    tolerance: float = 0.5,
    axis: str | None = None,
    limit: int | None = None,
    no_limit: bool = False,
    build_dir: str | None = None,
) -> dict:
    """Measure dimensions and feature sizes in a STEP/BREP file.

    Returns fresh full-policy delivery_readiness bound to the file hash, using
    the same geometry gates as run and the trusted cloud measurement worker.
    Known failed, pending or stale specification checks still block delivery;
    geometry_readiness remains separate. Recheck the same spec to clear it.

    Args:
        file: Path to the STEP/STP/BREP file.
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
        features: Include full per-solid, per-face, and per-edge measurement lists.
        cylinders_only: Return only cylindrical feature buckets and core metrics.
        diameter: Optional cylindrical feature diameter filter.
        tolerance: Diameter tolerance used with diameter.
        axis: Optional axis filter (+x, -x, +y, -y, +z, -z, other).
        limit: Optional maximum records per feature list.
        no_limit: Return complete feature lists. Can be very large.
    """
    args = ["measure", file]
    if features:
        args.append("--features")
    if cylinders_only:
        args.append("--cylinders-only")
    if diameter is not None:
        args.extend(["--diameter", str(diameter)])
    if tolerance != 0.5:
        args.extend(["--tolerance", str(tolerance)])
    if axis:
        args.extend(["--axis", axis])
    if limit is not None:
        args.extend(["--limit", str(limit)])
    if no_limit:
        args.append("--no-limit")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(meta=image_ui.TOOL_META, annotations=_WRITE_IDEMPOTENT)
def inspect(
    file: str,
    cwd: str,
    ids: bool = False,
    summary: bool = False,
    cavity: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    build_dir: str | None = None,
    entity_id: str | None = None,
    image: bool = False,
    isolate: bool = False,
    report: bool = False,
    report_images: bool = True,
    max_images: int = 9,
    text_budget: int = 2000,
    background: bool = False,
    wait_timeout: float | None = None,
    job_id: str | None = None,
    job_action: Literal["status", "wait", "resume", "cancel"] | None = None,
    response_snapshot: str | None = None,
    artifact: str | None = None,
    artifact_offset: int = 0,
    artifact_bytes: int = 3072,
    artifact_sha256: str | None = None,
    artifact_expires_at: str | None = None,
    context_window: int | None = None,
    response_budget: int | None = None,
    response_text_budget: int | None = None,
    image_budget: int | None = None,
    vision_profile: dict[str, Any] | None = None,
    full_response: bool = False,
    experimental_inspect: bool = False,
    delivery_dir: str | None = None,
    experimental_geometry_search: bool = False,
    query: dict[str, Any] | None = None,
    search_snapshot: str | None = None,
    cursor: str | None = None,
    search_id: str | None = None,
    page_size: int = 10,
    search_images: int = 10,
) -> Any:
    """Inspect topology of a STEP file (solids, shells, faces, edges, validity).

    Typed IDs, images, reports, jobs, snapshots and artifact-byte retrieval are
    available without opt-in. experimental_inspect is an ignored compatibility input.
    MCP Apps-capable clients display attached images in the tool's viewer;
    do not replace it with Markdown image/file links. Existing report image
    budgets still apply. A successful tool call does not prove human display.
    Exact search requires experimental_geometry_search=true on every call.
    query={"kind":"face","where":{"surface_type":"plane"}} starts a search;
    returned page.next and candidate_manifest.retrieve actions pin its results.
    See agentcad docs inspect and docs/geometry-search.md for filter schemas.
    search_images=0 omits images; page_size defaults to 10 (maximum 100).
    search_snapshot replays the first page; cursor continues it; search_id
    retrieves one match from that snapshot. Retained pages do no CAD work.

    Args:
        file: Path to the STEP file.
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
        ids: Include per-feature ID lists.
        summary: Include compact face/edge clusters.
        cavity: Measure saved-geometry cavity/hollowness facts (internal void
            shells, underside closure, center headroom, wall thicknesses) directly
            from saved B-rep geometry without modifying the model.
        limit: Optional maximum records per ID list and IDs per summary cluster.
        no_limit: Return complete ID lists. Can be very large.
        entity_id: Retrieve one typed ID from an imported or run-generated baseline's geometry manifest,
            or one region (region_vN_MAP_I) when file is a saved regions/<map>.json from show_regions().
        image: Return a labeled four-view PNG attachment plus its JSON record; for a region map,
            the saved full map PNG (image.scope = full_map).
        isolate: Show only the selected entity; requires image and entity_id.
        report: Return nested inspection plus a whole-response delivery audit,
            defaulting to 2000 estimated text tokens, and ranked image samples.
            retention reports the 30-day/512 MiB cache policy, expiry and protected
            checkpoint bytes. Configure [inspection.cache] in agentcad.toml.
            Expired job results fail explicitly with a fresh inspection action;
            resource_limit jobs stop and can resume after raising their quota.
        report_images: Prepare/deliver report images; false keeps the same analysis without images.
        max_images: Maximum distinct report images, 0..9; overall then alternating part/face-edge samples.
        text_budget: Estimated token allowance for the report JSON (compact UTF-8 bytes / 3).
        background: Start report in a detached local worker; return inspection_job.
        wait_timeout: Seconds to wait for report; deadline does not cancel its worker.
        job_id: Saved inspection job for this file. Uses its original image configuration.
        job_action: status, wait (default with job_id), resume or cancel. Requires job_id/report.
            Cancellation stops between stages and preserves completed artifacts.
        response_snapshot: Retrieve a complete saved delivery response with report=True,
            without CAD work. Returns historical_response; current never advances.
            References report expiry and possible earlier byte-quota eviction.
            Default retention is 30 days/64 MiB per build root; configure
            [inspection.snapshots] in agentcad.toml. Expired or evicted evidence
            fails explicitly with a fresh inspection action, never a substituted report.
        artifact: Read saved bytes over this tool: "manifest", "baseline", or an exact
            returned inventory/image path. Requires the original file/build_dir.
            Returns bounded base64 chunks with full SHA-256 and next.mcp arguments;
            no client filesystem access, CAD work or regeneration. Cannot combine
            with geometry/report/image/job controls. Existing --image attaches PNGs.
        artifact_offset: Byte offset; nonzero requires artifact_sha256 from first chunk.
        artifact_bytes: Maximum raw chunk bytes, 1..49152, default 3072. Encoding
            adds about one third; these explicit reads have no report token budget.
        artifact_sha256: Require the full file's returned SHA-256 on each continuation.
            Reject changed, expired, evicted or wrong-baseline evidence explicitly.
        artifact_expires_at: Retained-artifact expiry from the first chunk; required
            on its continuations. Generated next actions pin both hash and expiry.
        context_window: Derive a 5% combined response target from caller context tokens.
        response_budget: Override that target with a combined JSON/image estimated limit.
        response_text_budget: Bound complete JSON text; default is combined limit when
            known, otherwise 2000, including when no caller options are supplied.
            text_budget separately bounds report preparation.
        image_budget: Inline image-token limit. Without vision_profile, omit constrained images.
        vision_profile: Caller estimate {name: "host", tokens_per_image: 1000} per
            1024-square sheet. Inspect delivery fields for applied estimates/omissions.
        full_response: Skip whole-response compaction; a plain report has its
            previous flat shape. Report preparation limits still apply. Cannot
            combine with caller budgets. Harmless for already-unbounded ID lookups.
        delivery_dir: With image=True, copy the finished PNG to an existing
            absolute directory supplied by the client for the current chat.
            The agent passes this explicitly, not through automatic host injection.
            The MCP process must share that filesystem and be allowed to write.
            Keeps the model's PNG attachment and returns source/delivered paths,
            hash, and a separate workspace_delivery outcome. Retry the saved
            PNG through deliver_image without rerunning inspection. Reports,
            jobs, snapshots and raw artifact retrieval use deliver_image after
            obtaining a saved PNG; delivery_dir only supports image=True here.
            A copy does not prove that the client opens or displays the image.
    """
    if delivery_dir is not None and (not image or report or artifact is not None or job_id is not None or background or response_snapshot is not None):
        return {'command': 'inspect', 'status': 'error', '_exit_code': 1,
                'reason': 'invalid_workspace_delivery_mode',
                'message': 'delivery_dir requires a direct image=True request. Deliver saved report/job/artifact PNGs with deliver_image and their SHA-256.'}
    args = ["inspect", file]
    if experimental_geometry_search:
        args.append("--experimental-geometry-search")
    if query is not None:
        args.extend(["--query", json.dumps(query)])
    if search_snapshot is not None:
        args.extend(["--search-snapshot", search_snapshot])
    if cursor is not None:
        args.extend(["--cursor", cursor])
    if search_id is not None:
        args.extend(["--search-id", search_id])
    if page_size != 10:
        args.extend(["--page-size", str(page_size)])
    if search_images != 10:
        args.extend(["--search-images", str(search_images)])
    if experimental_inspect:
        args.append("--experimental-inspect")
    if artifact is not None:
        args.extend(["--artifact", artifact])
    if artifact_offset:
        args.extend(["--artifact-offset", str(artifact_offset)])
    if artifact_bytes != 3072:
        args.extend(["--artifact-bytes", str(artifact_bytes)])
    if artifact_sha256 is not None:
        args.extend(["--artifact-sha256", artifact_sha256])
    if artifact_expires_at is not None:
        args.extend(["--artifact-expires-at", artifact_expires_at])
    if full_response:
        args.append("--full-response")
    if report:
        args.append("--report")
    if background:
        args.append("--background")
    if wait_timeout is not None:
        args.extend(["--wait-timeout", str(wait_timeout)])
    if job_id is not None:
        args.extend(["--job", job_id])
    if job_action is not None:
        args.extend(["--job-action", job_action])
    if response_snapshot is not None:
        args.extend(["--response-snapshot", response_snapshot])
    if not report_images:
        args.append("--no-images")
    if report or max_images != 9:
        args.extend(["--max-images", str(max_images)])
    if report or text_budget != 2000:
        args.extend(["--text-budget", str(text_budget)])
    if entity_id is not None:
        args.extend(["--id", entity_id])
    if image:
        args.append("--image")
    if isolate:
        args.append("--isolate")
    if ids:
        args.append("--ids")
    if summary:
        args.append("--summary")
    if cavity:
        args.append("--cavity")
    if limit is not None:
        args.extend(["--limit", str(limit)])
    if no_limit:
        args.append("--no-limit")
    from agentcad.inspection_delivery import append_options
    append_options(args, dict(context_window=context_window, response_budget=response_budget,
                             response_text_budget=response_text_budget, image_budget=image_budget, vision_profile=vision_profile))
    result = _invoke(_build_args(args, build_dir), cwd=cwd)
    if "region_map" in result:
        return _with_region_map_image(result, cwd=cwd)
    report_payload = result.get("inspection", result)
    media = report_payload.get("media", []) if report else []
    if result.get("operation") == "geometry_search":
        media = result.get("media", [])
    if image and result.get("image", {}).get("status") == "success":
        media = [{"png": result["image"]["png"], "sha256": result["image"]["png_sha256"]}]
        if delivery_dir is not None:
            source = str(Path(os.path.abspath(Path(cwd) / result['image']['png'])))
            reference = {'source_path': source, 'sha256': result['image']['png_sha256'], 'mime_type': 'image/png'}
            result['workspace_delivery'] = _workspace_images([reference], delivery_dir, cwd=cwd)
    packaged = _with_images(result, media, cwd=cwd,
                            image_root=report_payload["inventory"]["image_root"] if report and media else None)
    if image_ui.supported(mcp):
        return image_ui.present(packaged, operation='inspect', descriptors=media)
    return packaged


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def check_spec(file: str, spec_file: str | None = None, cwd: str | None = None, build_dir: str | None = None,
               complete: bool = False, experimental_changes: bool = False) -> dict:
    """Check a file/spec or inspect a retained revision's pinned check receipt.

    File checks persist hash-bound intent_validation and delivery_readiness.
    Failed, pending or stale checks block delivery until the same policy passes.
    Geometry validity stays separate. Optional spec_id names independent policies.
    File checks return passed, matched_features, and missing_features. Revision
    reads return the saved receipt, validation_state, and check lifecycle.

    Args:
        file: STEP/STP/BREP path, or a returned retained revision ID.
        spec_file: JSON cylindrical-feature spec for file checks. Omit for a
            retained revision: its requirements are already pinned.
        complete: Complete deferred checks and settle the original automatic
            acceptance if still current. Staged/superseded work stays unaccepted.
            current_advanced reports a fresh acceptance; promotion is its durable
            decision, separate from passed/validation_state. Reads are read-only.
        cwd: Source project directory (or a subdirectory); defaults to current.
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
    """
    args = _experimental(["check-spec", file], experimental_changes)
    if spec_file is not None:
        args.append(spec_file)
    if complete:
        args.append("--complete")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def promote(idempotency_key: str, cwd: str, revision: str | None = None,
            status: bool = False, target: Literal["cad"] = "cad",
            build_dir: str | None = None, experimental_changes: bool = False) -> dict:
    """Accept an exact saved CAD revision or read its durable operation status.

    Save idempotency_key before sending. revision is a returned retained ID;
    omit it with status=True to read the original decision without mutation.
    Retrying the same revision/key resumes copying or replays its saved receipt.
    A key cannot name another revision/target. Failed checks and changed selection
    refuse acceptance; complete evidence or repair, then use a new key.
    No CAD source is executed. Staged candidates remain unaccepted until this
    explicit call. Replay/status reports current_advanced=False and separately
    identifies the original receipt versus the currently accepted revision.
    build_dir selects the same artifact/history root used to stage the candidate.
    """
    args = _experimental(["promote"], experimental_changes)
    if revision is not None:
        args.append(revision)
    args.extend(["--idempotency-key", idempotency_key, "--target", target])
    if status:
        args.append("--status")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def changes_list(cwd: str, build_dir: str | None = None, limit: int = 20, before: str | None = None,
                 experimental_changes: bool = False) -> dict:
    """Read retained CAD attempts, including failures and interrupted work.

    Newest first, limit 1..100 (default 20). Unreadable/missing request records
    follow attempts with known ordering. Continue with returned next_before.
    Each row uses its immutable r_ revision ID, not a display label. Working and
    accepted selections are separate. Damaged rows report integrity=unavailable;
    other history stays readable. Never selects, accepts, checks or reruns CAD.
    """
    args = _experimental(["changes", "list", "--limit", str(limit)], experimental_changes)
    if before is not None:
        args.extend(["--before", before])
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def changes_show(revision: str, cwd: str, build_dir: str | None = None,
                 experimental_changes: bool = False) -> dict:
    """Read a retained revision's verified source, geometry, checks and diagnostics.

    revision is a returned r_ ID, working, or accepted (resolved once per call).
    Labels and paths are not accepted as IDs. Source/geometry/artifact paths name
    immutable retained files; edited working scripts are not read. Checks are
    latest saved evidence; promotion receipts preserve their original decisions.
    Diagnostic text is capped at 2000 characters per field; use records.outcome
    for full logs/artifact references. Artifacts/promotions are bounded with
    omitted counts. No geometry is substituted for a no-output failed revision.
    This is read-only and does not complete checks or accept the candidate.
    """
    return _invoke(_build_args(_experimental(["changes", "show", revision], experimental_changes), build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def changes_compare(baseline: str, revision: str, cwd: str, build_dir: str | None = None,
                    experimental_changes: bool = False) -> dict:
    """Compare exact retained revisions' saved measurements, checks and policies.

    Each reference is an r_ ID, working, or accepted, resolved once. Reports
    policy/definition changes separately from pass/fail changes, so a relaxed
    requirement cannot masquerade as preserved geometry. Numeric deltas use
    stored execution metrics; they do not prove occupied-space equality. No CAD
    executes, checks complete, selection changes or promotion occurs. For a new
    geometric analysis use the returned diff action on the two verified STEPs;
    missing geometry is explicit and never replaced by the accepted model.
    """
    return _invoke(_build_args(_experimental(["changes", "compare", baseline, revision], experimental_changes), build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def changes_restore(idempotency_key: str, cwd: str, revision: str | None = None,
                    label: str | None = None, status: bool = False,
                    build_dir: str | None = None, experimental_changes: bool = False) -> dict:
    """Restore verified saved source/model/artifacts as NEW STAGED work.

    Supply revision (r_ ID, working, accepted), label and a unique key. Current
    intended requirements apply; older geometry can fail them. No CAD executes,
    accepted model/history is unchanged. Copied review assets are historical;
    use view on the returned revision for a fresh review. Retry identical inputs
    with the same key. status=true needs only the key/cwd/build_dir and reads
    the original result without executing, selecting or checking again.
    """
    args = _experimental(["changes", "restore"], experimental_changes)
    if revision is not None:
        args.append(revision)
    args.extend(["--idempotency-key", idempotency_key])
    if label is not None:
        args.extend(["--label", label])
    if status:
        args.append("--status")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def changes_repair(idempotency_key: str, cwd: str, revision: str | None = None,
                   source: str | None = None, label: str | None = None,
                   params: str | None = None, status: bool = False,
                   build_dir: str | None = None, experimental_changes: bool = False) -> dict:
    """Execute edited Python CAD source as NEW STAGED work linked to a revision.

    Supply revision, source, label and a unique key. Inherits saved runtime and
    parameter overrides, plus current intended requirements. params optionally
    replaces pinned overrides using key=value,key2=value2 (empty string clears). Never accepts the result;
    review, then explicitly promote. Imported CAD supports restore only.
    Identical retry/key replays; changed inputs need a new key. status=true
    accepts only the key/cwd/build_dir, works without source, and never executes
    source or changes selection. Interrupted requests never automatically rerun.
    """
    args = _experimental(["changes", "repair"], experimental_changes)
    if revision is not None:
        args.append(revision)
    if source is not None:
        args.append(source)
    args.extend(["--idempotency-key", idempotency_key])
    if label is not None:
        args.extend(["--label", label])
    if params is not None:
        args.extend(["--params", params])
    if status:
        args.append("--status")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def docs(
    section: str | None = None,
    runtime: str | None = None,
    cwd: str | None = None,
    build_dir: str | None = None,
) -> dict:
    """Show build123d documentation, or explicit CadQuery compatibility docs.

    Args:
        section: Optional section name (quickstart, commands, helpers, patterns, etc).
        runtime: Optional runtime override. Pass ``cadquery`` to retrieve the
            same compatibility docs as ``agentcad docs --runtime cadquery``.
        cwd: Optional source project directory for runtime-aware documentation.
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only.
    """
    args = ["docs"]
    if section:
        args.append(section)
    if runtime:
        args.extend(["--runtime", runtime])
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def context(cwd: str, build_dir: str | None = None, experimental_changes: bool = False) -> dict:
    """Show project state, including interrupted-version recovery candidates.

    Args:
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Initialize this root first.
    """
    return _invoke(_build_args(_experimental(["context"], experimental_changes), build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def recover(version_dir: str, cwd: str, make_current: bool = False, build_dir: str | None = None,
            experimental_changes: bool = False) -> dict:
    """Validate and reconcile an interrupted version directory safely.

    Args:
        version_dir: Direct version directory name reported by context.
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
        make_current: Explicitly make the recovered successful version current.
    """
    args = _experimental(["recover", version_dir], experimental_changes)
    if make_current:
        args.append("--make-current")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def diff(ref1: str, ref2: str, cwd: str, build_dir: str | None = None) -> dict:
    """Compare two versions by number or label.

    Args:
        ref1: First version reference (number or label).
        ref2: Second version reference (number or label).
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
    """
    return _invoke(_build_args(["diff", ref1, ref2], build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def viewer(
    cwd: str,
    action: Literal["open", "status", "stop", "configure"] = "open",
    build_dir: str | None = None,
    experimental_changes: bool = False,
    revision: str | None = None,
    config: dict[str, Any] | None = None,
    reset_config: bool = False,
    open_browser: bool = True,
) -> dict:
    """Open, configure, read status for, or stop the canonical local project viewer.

    Use action='configure' (or pass config to action='open') to steer the
    active live viewer tab in place without spawning a separate viewer. Each
    configure call replaces the active viewer_config (use reset_config=True to
    clear it).

    ViewerConfig keys:
      mode: 'single-a'|'single-b'|'side-by-side'|'overlay'|'agent-view'|'parts'|'spec'
      camera: {'preset': 'iso'|'top'|'bottom'|'front'|'back'|'left'|'right'|'lower_iso'}
              or {'position': [x, y, z], 'target': [x, y, z]} (CAD mm)
      parts: {'selected', 'focus', 'isolated': [...], 'hidden': [...],
              'focus_group', 'isolated_groups': [...], 'hidden_groups': [...],
              'ghost_rest': bool}
      section: {'enabled': bool, 'axis': 'x'|'y'|'z', 'offset_mm': float, 'flip': bool}
      panels: {'spec_open': bool, 'comments_open': bool}
      handoff: {'label': str, 'note': str, 'selected_entity_ids': [...]}

    Experimental projects require experimental_changes=true to open. They
    follow working geometry, distinguish accepted delivery, and label older
    geometry after no-output failures. Status with opt-in returns the same
    working/selected/displayed/accepted IDs as the human viewer without preparing
    media or changing selection. Use view(file=REVISION) for a pinned historical
    review. Existing pins stay fixed across builds, checks and acceptance.
    Optional revision selects a pinned revision's read-only status (status only).
    """
    args = _experimental(["viewer", action], experimental_changes)
    if revision is not None:
        args.extend(["--revision", revision])
    if config is not None:
        args.extend(["--config-json", json.dumps(config)])
    if reset_config:
        args.append("--reset-config")
    if not open_browser:
        args.append("--no-open")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def view(
    file: str,
    cwd: str,
    file_b: str | None = None,
    overlay: bool = False,
    measure: bool = False,
    spec_file: str | None = None,
    validation: bool = False,
    config: dict[str, Any] | None = None,
    open_browser: bool = True,
    build_dir: str | None = None,
    experimental_changes: bool = False,
) -> dict:
    """Open a GLB, STEP, comparison pair, or retained revision in the canonical live viewer.

    Routes through the local loopback HTTP viewer service with persistent
    review comments enabled (auto-initializing the project if needed). Share
    the returned canonical url / project_viewer.url with the human; snapshot_url
    is an offline read-only fallback. Pass config (ViewerConfig: mode, camera,
    parts {selected, focus, isolated, hidden, focus_group, isolated_groups,
    hidden_groups, ghost_rest}, section, panels {spec_open, comments_open},
    handoff {label, note, selected_entity_ids}) to configure the initial view.

    Args:
        file: GLB/STEP path, or retained revision ID to review its diagnostic
            geometry and check receipt without changing current.
        file_b: Optional second GLB/STEP file to open in side-by-side or overlay diff mode.
        overlay: With file_b, open in tinted overlay comparison mode.
        measure: Embed measurement review data in Spec check mode.
        spec_file: Optional JSON spec file to run check-spec in Spec check mode.
        validation: Show failure markers and conditional repair guidance for a STEP file.
        config: Optional declarative ViewerConfig object (same schema as viewer).
        open_browser: Whether to open/reuse a browser window (default True).
        cwd: Source project directory (or a subdirectory).
        build_dir: Optional artifact/history root, relative to the project root.
            Overrides agentcad.toml for this call only. Use returned artifact paths.
    """
    args = _experimental(["view", file], experimental_changes)
    if file_b is not None:
        args.append(file_b)
    if overlay:
        args.append("--overlay")
    if measure:
        args.append("--measure")
    if spec_file is not None:
        args.extend(["--spec", spec_file])
    if validation:
        args.append("--validation")
    if config is not None:
        args.extend(["--config-json", json.dumps(config)])
    if not open_browser:
        args.append("--no-open")
    return _invoke(_build_args(args, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def review_list(
    cwd: str,
    status: Literal["draft", "open", "addressed", "resolved"] | None = None,
    build_dir: str | None = None,
) -> dict:
    """List spatial review comments saved in the project's canonical live viewer.

    Returns sent comments (open, addressed, resolved) by default; pass
    status='draft' explicitly to inspect unsent browser drafts.
    """
    subargs = ["list"]
    if status is not None:
        subargs.extend(["--status", status])
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)


@mcp.tool(annotations=_READ_ONLY)
def review_show(
    comment_id: str,
    cwd: str,
    build_dir: str | None = None,
) -> dict:
    """Show full details, anchor coordinates, provenance, and replies for one review comment."""
    return _invoke(_review_args(["show", comment_id], build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def review_comment(
    message: str,
    part_id: str,
    cwd: str,
    scope: Literal["current", "previous", "both"] = "current",
    version: str = "current",
    point_mm: str | list[float] | None = None,
    build_dir: str | None = None,
) -> dict:
    """Create a new agent-authored spatial review comment pinned to a named part.

    point_mm optionally pins an exact CAD-space point in mm, either as a
    [x, y, z] list of three finite numbers or a comma-separated "X,Y,Z" string.
    """
    subargs = [
        "comment",
        "--message",
        message,
        "--part",
        part_id,
        "--scope",
        scope,
        "--version",
        version,
    ]
    if point_mm is not None:
        if isinstance(point_mm, list):
            if len(point_mm) != 3 or any(type(v) is bool or not isinstance(v, (int, float)) for v in point_mm):
                return {
                    "command": "review",
                    "status": "error",
                    "message": "point_mm must be a [x, y, z] list of 3 finite numbers or an 'X,Y,Z' string.",
                    "_exit_code": 1,
                }
            point_str = ",".join(str(v) for v in point_mm)
        else:
            point_str = point_mm
        subargs.append(f"--point-mm={point_str}")
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE)
def review_reply(
    comment_id: str,
    message: str,
    cwd: str,
    version: str | None = None,
    build_dir: str | None = None,
) -> dict:
    """Reply to an existing review comment thread as the agent."""
    subargs = ["reply", comment_id, "--message", message]
    if version is not None:
        subargs.extend(["--version", version])
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def review_mark_addressed(
    comment_id: str,
    version: str,
    cwd: str,
    message: str | None = None,
    build_dir: str | None = None,
) -> dict:
    """Mark an open human review comment addressed by a saved version or retained revision ID."""
    subargs = ["mark-addressed", comment_id, "--version", version]
    if message is not None:
        subargs.extend(["--message", message])
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def review_resolve(
    comment_id: str,
    cwd: str,
    message: str | None = None,
    version: str | None = None,
    build_dir: str | None = None,
) -> dict:
    """Resolve an open or addressed review comment thread as the agent."""
    subargs = ["resolve", comment_id]
    if message is not None:
        subargs.extend(["--message", message])
    if version is not None:
        subargs.extend(["--version", version])
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def review_reopen(
    comment_id: str,
    cwd: str,
    message: str | None = None,
    build_dir: str | None = None,
) -> dict:
    """Reopen a resolved review comment thread as the agent."""
    subargs = ["reopen", comment_id]
    if message is not None:
        subargs.extend(["--message", message])
    return _invoke(_review_args(subargs, build_dir), cwd=cwd)
