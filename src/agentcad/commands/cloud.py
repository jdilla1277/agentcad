"""Explicit cloud operations; all network behavior lives in the shared adapter."""

import json
import webbrowser

import click

from agentcad.cloud import cloud_call


def _emit(operation, **kwargs):
    _emit_result(cloud_call(operation, **kwargs))


def _emit_result(result):
    click.echo(json.dumps(result))
    if result.get("status") in {"error", "failed"}:
        raise SystemExit(1)


project_arg = click.argument("project")
version_arg = click.argument("version", type=click.IntRange(min=1))
retry_option = click.option("--idempotency-key", help="Reuse this key and identical input after a lost response.")
cwd_option = click.option("--cwd", type=click.Path(file_okay=False), help="Resolve explicit local files relative to this directory.")


@click.group()
def cloud():
    """Use hosted CAD projects with a connected CLI or an API key.

    Run agentcad account connect and approve in your browser, or set AGENTCAD_API_URL, AGENTCAD_KEY_ID, and AGENTCAD_KEY_SECRET in the
    process environment. Personal keys use AGENTCAD_API_URL and AGENTCAD_API_KEY instead.
    See agentcad docs cloud. No local project is needed.
    Use agentcad cloud docs for live first-use guides, without credentials.
    """


@cloud.group()
def projects():
    """Create, list, or read projects owned by the configured account."""


@projects.command("create")
@click.option("--name", required=True)
@click.option("--runtime", type=click.Choice(["build123d", "cadquery"]), default="build123d", show_default=True)
def create_project(name, runtime):
    """Create a hosted project."""
    _emit("create_project", name=name, runtime=runtime)


@projects.command("list")
def list_projects():
    """List the configured account's projects."""
    _emit("projects")


@projects.command("get")
@project_arg
def get_project(project):
    """Read one hosted project."""
    _emit("project", project=project)


@cloud.command("run")
@project_arg
@click.argument("script")
@click.option("--label", required=True, help="Version label; quote names with spaces. See agentcad docs cloud for character limits.")
@retry_option
@cwd_option
@click.option("--export", "mesh_format", type=click.Choice(["glb"]), help="Generate a part-aware GLB during this build.")
def run(project, script, label, idempotency_key, cwd, mesh_format):
    """Upload one explicit Python CAD script; return a job immediately."""
    _emit("run", project=project, script=script, label=label, idempotency_key=idempotency_key, cwd=cwd, export_glb=mesh_format == "glb")


@cloud.command("import")
@project_arg
@click.argument("file")
@retry_option
@cwd_option
def import_step(project, file, idempotency_key, cwd):
    """Upload one explicit STEP file; return a job immediately."""
    _emit("import_step", project=project, file=file, idempotency_key=idempotency_key, cwd=cwd)


@cloud.command("measure")
@project_arg
@version_arg
def measure(project, version):
    """Read a stored version's measurements."""
    _emit("measure", project=project, version=version)


@cloud.command("inspect")
@project_arg
@version_arg
@click.option("--ids", is_flag=True)
@click.option("--summary", is_flag=True)
@click.option("--limit", type=click.IntRange(1, 1000), default=100, show_default=True)
@click.option("--validate-only", is_flag=True)
@retry_option
def inspect(project, version, ids, summary, limit, validate_only, idempotency_key):
    """Inspect a stored version; return a job immediately."""
    _emit("inspect", project=project, version=version, ids=ids, summary=summary, limit=limit,
          validate_only=validate_only, idempotency_key=idempotency_key)


@cloud.command("check-spec")
@project_arg
@version_arg
@click.argument("spec_file")
@retry_option
@cwd_option
def check_spec(project, version, spec_file, idempotency_key, cwd):
    """Upload an explicit JSON spec for a stored version; return a job."""
    _emit("check_spec", project=project, version=version, spec_file=spec_file, idempotency_key=idempotency_key, cwd=cwd)


@cloud.command("render")
@project_arg
@version_arg
@retry_option
def render(project, version, idempotency_key):
    """Request the fixed isometric PNG of a stored version; return a job."""
    _emit("render", project=project, version=version, idempotency_key=idempotency_key)


@cloud.command("diff")
@project_arg
@click.argument("from_version", type=click.IntRange(min=1))
@click.argument("to_version", type=click.IntRange(min=1))
@retry_option
def diff(project, from_version, to_version, idempotency_key):
    """Compare two stored versions in source order; return a job."""
    _emit("diff", project=project, from_version=from_version, to_version=to_version, idempotency_key=idempotency_key)


@cloud.command("export")
@project_arg
@version_arg
@click.option("--format", "formats", required=True, help="Comma-separated whole-model formats: stl, obj, glb.")
@retry_option
def export(project, version, formats, idempotency_key):
    """Export a saved cloud version; return a job without rebuilding CAD."""
    _emit("export", project=project, version=version, formats=[fmt.strip() for fmt in formats.split(",")],
          idempotency_key=idempotency_key)


@cloud.command("job")
@project_arg
@click.argument("job")
@click.option("--wait", is_flag=True, help="Poll this job for up to 30 seconds.")
@click.option("--wait-seconds", type=click.IntRange(0, 60), default=None, help="Explicit polling window, at most 60 seconds.")
@click.option("--experimental-changes", is_flag=True, help="WIP: opt in for this staged-job read.")
def job(project, job, wait, wait_seconds, experimental_changes):
    """Read job status and its completed result or measurement. Never resubmit."""
    _emit("job", project=project, job=job, wait_seconds=wait_seconds if wait_seconds is not None else 30 if wait else 0, experimental_changes=experimental_changes)


@cloud.command("download")
@project_arg
@click.argument("destination")
@click.option("--job", default=None)
@click.option("--kind", type=click.Choice(["step", "render", "report", "stl", "obj", "glb"]), default="step", show_default=True)
@click.option("--version", type=click.IntRange(min=1), default=None)
@click.option("--path", default=None, help="Returned version-relative output.step path.")
@click.option("--overwrite", is_flag=True)
@cwd_option
def download(project, destination, job, kind, version, path, overwrite, cwd):
    """Save a private artifact to an explicit local destination.

    Use --job and --kind, or --version and --path for a STEP reference.
    Existing files are preserved unless --overwrite is explicit.
    """
    _emit("download", project=project, destination=destination, job=job, kind=kind,
          version=version, path=path, overwrite=overwrite, cwd=cwd)


@cloud.command("activity")
@click.option("--limit", type=click.IntRange(1, 100), default=25, show_default=True)
@click.option("--cursor", default=None, help="Continue with the next_cursor from the previous response.")
def activity(limit, cursor):
    """Read recent cloud jobs for this account, newest first."""
    _emit("activity", limit=limit, cursor=cursor)


@cloud.command("docs")
@click.argument("page", required=False)
@click.option("--format", "output_format", type=click.Choice(["markdown", "json"]), default="markdown", show_default=True)
def docs(page, output_format):
    """List live cloud guides or read PAGE. No account or API key is needed.

    Markdown is the default. Use --format json for structured output.
    Reads the same service-owned content as agentcad.dev/docs/cloud.
    AGENTCAD_DOCS_URL selects an HTTPS website origin for preview testing.
    Local CAD reference documentation remains available with agentcad docs.
    """
    from agentcad.cloud_docs import read_docs
    result = read_docs(page)
    if result["status"] == "error":
        click.echo(json.dumps(result))
        raise SystemExit(1)
    if output_format == "markdown":
        content = result.get("content")
        if content is None:
            content = "# Cloud guides\n\n" + "\n".join(
                f"- {item['id']}: {item['title']} ({item['availability']})\n  {item['url']}"
                for item in result["pages"])
        click.echo(content, nl=not content.endswith("\n"))
    else:
        click.echo(json.dumps(result))


@cloud.group()
def billing():
    """Read cloud prices and credits or purchase prepaid cloud credits."""


@billing.command("prices")
def billing_prices():
    """Read the compute rate, minimum, and maximum by job type."""
    _emit("billing_prices")


@billing.command("status")
def billing_status():
    """Read signup credits, paid balance and reserved credit in USD."""
    _emit("billing")


@billing.command("statement")
@click.option("--limit", default=50, type=click.IntRange(1, 100))
@click.option("--before", help="Exact next_cursor from the previous statement page.")
def billing_statement(limit, before):
    """Read a page of credit/usage ledger entries, newest first."""
    _emit("billing_statement", limit=limit, before=before)


@billing.command("top-up")
@click.option("--amount-usd", required=True, help="Reviewed prepaid purchase, from 10 to 1000 USD.")
@click.option("--idempotency-key", required=True, help="Save a unique key before calling; reuse it after a lost response.")
@click.option("--accept-credit-terms", required=True, help="Version of the credit terms reviewed by the owner (e.g. credit-terms-2026-12-11).")
@click.option("--test-mode", is_flag=True, default=False, help="Use Stripe test mode on test-enabled preview hosts.")
@click.option("--no-browser", is_flag=True, help="Return the checkout link without opening a browser.")
def billing_top_up(amount_usd, idempotency_key, accept_credit_terms, test_mode, no_browser):
    """Create and open a Stripe Checkout link after owner agreement."""
    result = cloud_call(
        "billing_top_up", amount_usd=amount_usd, idempotency_key=idempotency_key,
        accepted_credit_terms_version=accept_credit_terms, test_mode=test_mode,
    )
    if result.get("status") == "success":
        opened = False
        if not no_browser and result.get("checkout_state") == "open":
            try:
                opened = bool(webbrowser.open(result["checkout_url"]))
            except (OSError, webbrowser.Error):
                pass  # The verified link remains available in the JSON result.
        result["browser_opened"] = opened
    _emit_result(result)


@billing.command("top-up-status")
@click.argument("top_up_id")
@click.option("--test-mode", is_flag=True, default=False, help="Read a test-mode top-up receipt.")
def billing_top_up_status(top_up_id, test_mode):
    """Read a top-up's confirmed credit; the return URL never grants funds."""
    _emit("billing_top_up_status", top_up_id=top_up_id, test_mode=test_mode)


@cloud.group()
def changes():
    """WIP: stage and inspect candidates without replacing accepted geometry."""


@changes.command("run")
@project_arg
@click.argument("script")
@click.option("--label", required=True)
@click.option("--idempotency-key", required=True, help="Save this key before submitting; reuse it for identical retries.")
@click.option("--requirements", "requirements_file", type=click.Path(dir_okay=False), help="Declared-check JSON file; omission inherits the selected policy.")
@click.option("--experimental-changes", is_flag=True)
@cwd_option
def stage(project, script, label, idempotency_key, requirements_file, experimental_changes, cwd):
    """Submit a staged edit. Even passing candidates remain unaccepted."""
    _emit("stage", project=project, script=script, label=label, idempotency_key=idempotency_key,
          requirements_file=requirements_file, experimental_changes=experimental_changes, cwd=cwd)


@changes.command("show")
@project_arg
@click.argument("revision")
@click.option("--experimental-changes", is_flag=True)
def show_change(project, revision, experimental_changes):
    """Read retained checks/source/geometry, including failed or interrupted attempts."""
    _emit("change", project=project, revision=revision, experimental_changes=experimental_changes)


@changes.command("download")
@project_arg
@click.argument("revision")
@click.argument("destination")
@click.option("--kind", type=click.Choice(["step", "source"]), default="step", show_default=True)
@click.option("--experimental-changes", is_flag=True)
@click.option("--overwrite", is_flag=True)
@cwd_option
def download_change(project, revision, destination, kind, experimental_changes, overwrite, cwd):
    """Download exact diagnostic STEP or source; never fall back to accepted geometry."""
    _emit("change_download", project=project, revision=revision, destination=destination, kind=kind,
          experimental_changes=experimental_changes, overwrite=overwrite, cwd=cwd)


@cloud.group()
def retention():
    """Read or change account-wide remote design retention. Web shows status only."""


@retention.command("status")
def retention_status():
    """Read the policy and daily deletion status."""
    _emit("retention")


def _duration(value):
    return {"keep": None, "1h": 3600, "1d": 86400, "7d": 604800, "30d": 2592000}[value]


@retention.command("preview")
@click.option("--after", required=True, type=click.Choice(["keep", "1h", "1d", "7d", "30d"]))
def retention_preview(after):
    """Preview existing-file impact before saving a policy."""
    _emit("retention_preview", delete_after_seconds=_duration(after))


@retention.command("set")
@click.option("--after", required=True, type=click.Choice(["keep", "1h", "1d", "7d", "30d"]))
@click.option("--revision", required=True, type=click.IntRange(min=0))
@click.option("--confirm", required=True, help="Confirmation token from the exact owner-approved preview.")
def retention_set(after, revision, confirm):
    """Apply a reviewed policy to existing and future files. Expiration is irreversible."""
    _emit("retention_set", delete_after_seconds=_duration(after), expected_revision=revision, confirmation=confirm)
