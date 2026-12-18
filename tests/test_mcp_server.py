"""Tests for agentcad MCP server."""

import json
import os

import pytest

from agentcad.mcp import server
from agentcad.mcp.server import (
    mcp,
    _invoke,
    _format_result,
    check_spec,
)


# --- Tool registration ---


EXPECTED_TOOLS = {
    "import_cad", "run", "render", "export", "measure", "inspect", "check_spec",
    "docs", "context", "recover", "diff", "view", "promote",
}


def _tool_names():
    return {t.name for t in mcp._tool_manager.list_tools()}


def test_mcp_server_has_all_tools():
    names = _tool_names()
    for tool in EXPECTED_TOOLS:
        assert tool in names, f"Missing tool: {tool}"


def test_mcp_no_daemon_tool():
    assert "daemon" not in _tool_names()


def test_mcp_feedback_tool_registered():
    assert "feedback" in _tool_names()


def test_mcp_no_init_tool():
    assert "init" not in _tool_names()


# --- _invoke helper ---


def test_invoke_docs_returns_json():
    result = _invoke(["docs", "quickstart"])
    assert result["command"] == "docs"
    assert result["status"] == "success"
    assert "content" in result


def test_invoke_error_returns_exit_code():
    result = _invoke(["context"])  # no manifest → error
    assert result["_exit_code"] != 0


def test_invoke_cwd_parameter(tmp_path, monkeypatch):
    """cwd parameter should change the working directory for the command."""
    from agentcad.cli import cli
    from click.testing import CliRunner

    runner = CliRunner()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTCAD_DAEMON", "1")
    runner.invoke(cli, ["init", "--name", "test_project"])

    # Call from a different directory using cwd
    original = os.getcwd()
    result = _invoke(["context"], cwd=str(tmp_path))
    assert result["status"] == "success"
    # Verify cwd was restored
    assert os.getcwd() == original


# --- Tool response tests ---


def test_docs_tool_returns_content():
    result = _invoke(["docs", "quickstart"])
    assert result["status"] == "success"
    assert len(result["content"]) > 0


def test_docs_mcp_accepts_runtime_override(monkeypatch):
    calls = []

    def fake_invoke(args, cwd=None):
        calls.append((args, cwd))
        return {"status": "success", "runtime": "cadquery"}

    monkeypatch.setattr(server, "_invoke", fake_invoke)
    result = server.docs("preamble", "cadquery")

    assert result["runtime"] == "cadquery"
    assert calls == [(
        ["docs", "preamble", "--runtime", "cadquery"],
        None,
    )]


def test_run_mcp_passes_core_only_fast_path(monkeypatch):
    calls = []

    def fake_invoke(args, cwd=None):
        calls.append((args, cwd))
        return {"status": "success"}

    monkeypatch.setattr(server, "_invoke", fake_invoke)
    result = server.run(
        "part.py", cwd="/tmp/project", output="fast",
        preview=False, diff=False, view=False,
    )

    assert result["status"] == "success"
    assert calls == [(
        [
            "run", "part.py", "--label", "fast",
            "--no-preview", "--no-diff", "--no-view",
        ],
        "/tmp/project",
    )]


def test_import_cad_forwards_cli_controls(monkeypatch):
    calls = []

    def fake_invoke(args, cwd=None):
        calls.append((args, cwd))
        return {"command": "import", "status": "success", "_exit_code": 0}

    monkeypatch.setattr(server, "_invoke", fake_invoke)
    result = server.import_cad(
        "supplier.step", "/tmp/project", label="first part", initialize=True,
        runtime="build123d", validation_profile="kernel", view=False, diff=False,
        report=False, report_images=False, max_images=2, text_budget=1500,
        build_dir="artifacts with spaces", idempotency_key="supplier:1",
        checks_file="requirements with spaces.json", defer_checks=True,
        inspection_wait_timeout=0.5,
    )
    assert result["status"] == "success"
    assert calls == [([
        "import", "supplier.step", "--idempotency-key", "supplier:1", "--label", "first part", "--init", "--runtime", "build123d",
        "--validation-profile", "kernel", "--no-view", "--no-diff", "--no-report",
        "--no-inspection-image", "--max-images", "2", "--text-budget", "1500",
        "--checks", "requirements with spaces.json", "--defer-checks",
        "--inspection-wait-timeout", "0.5",
        "--build-dir", "artifacts with spaces",
    ], "/tmp/project")]


@pytest.mark.parametrize("name,arguments,required", [
    ("promote", {"cwd": "/tmp", "idempotency_key": "x", "unknown": True}, {"cwd", "idempotency_key"}),
    ("run", {"cwd": "/tmp", "script": "part.py", "staged": True}, {"cwd", "script"}),
])
def test_acceptance_tool_schema_rejects_unknown_arguments_before_work(monkeypatch, name, arguments, required):
    import asyncio
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == name)
    assert tool.inputSchema["additionalProperties"] is False
    assert set(tool.inputSchema["required"]) == required
    monkeypatch.setattr(server, "_invoke", lambda *a, **k: pytest.fail("Invalid arguments started promotion"))
    with pytest.raises(ValueError, match=f"Invalid {name} arguments"):
        asyncio.run(mcp.call_tool(name, arguments))


def test_import_cad_schema_is_closed_and_rejects_unknown_options(monkeypatch, tmp_path):
    import asyncio

    declared = next(tool for tool in asyncio.run(mcp.list_tools()) if tool.name == "import_cad")
    assert declared.inputSchema["additionalProperties"] is False
    assert set(declared.inputSchema["required"]) == {"file", "cwd"}
    assert declared.inputSchema["properties"]["report"]["default"] is None
    assert declared.inputSchema["properties"]["report_images"]["default"] is None
    assert declared.inputSchema["properties"]["experimental_inspect"]["default"] is False
    assert declared.inputSchema["properties"]["checks_file"]["default"] is None
    assert declared.inputSchema["properties"]["defer_checks"]["default"] is False
    assert declared.outputSchema is None  # Image-bearing CallToolResult must pass through.
    monkeypatch.setattr(server, "_invoke", lambda *a, **k: pytest.fail("Invalid arguments started an import"))
    with pytest.raises(ValueError, match="Invalid import_cad arguments"):
        asyncio.run(mcp.call_tool("import_cad", {"file": "part.step", "cwd": str(tmp_path), "initialize": True, "unknown_option": True}))
    with pytest.raises(ValueError, match="Invalid import_cad arguments"):
        asyncio.run(mcp.call_tool("import_cad", {"file": "part.step", "cwd": str(tmp_path), "runtime": "not-a-runtime"}))
    assert not list(tmp_path.iterdir())


def test_inspect_attachment_failure_keeps_existing_error_contract(monkeypatch, tmp_path):
    import hashlib

    png = tmp_path / "invalid.png"
    png.write_bytes(b"not a PNG")
    monkeypatch.setattr(server, "_invoke", lambda *a, **k: {
        "command": "inspect", "status": "success", "_exit_code": 0,
        "image": {"status": "success", "png": str(png), "png_sha256": hashlib.sha256(png.read_bytes()).hexdigest()},
    })
    result = server.inspect(file="part.step", cwd=str(tmp_path), image=True)
    assert result["status"] == "error"
    assert result["_exit_code"] == 1
    assert result["image"]["status"] == "failed"
    assert "not a PNG" in result["image"]["message"]


def test_docs_mcp_runtime_override_returns_cadquery_content():
    result = server.docs("quickstart", "cadquery")

    assert result["status"] == "success"
    assert result["runtime"] == "cadquery"
    assert "cq.Workplane" in result["content"]


def test_mcp_descriptions_are_build123d_forward():
    assert "build123d" in server.run.__doc__
    assert "build123d or CadQuery" not in server.run.__doc__
    assert "--runtime cadquery" in server.docs.__doc__


def test_context_tool_error_without_manifest():
    result = _invoke(["context"])
    assert result["status"] == "error"


def test_context_tool_success_with_project(tmp_path, monkeypatch):
    from agentcad.cli import cli
    from click.testing import CliRunner

    runner = CliRunner()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTCAD_DAEMON", "1")
    runner.invoke(cli, ["init", "--name", "test_project"])

    result = _invoke(["context"], cwd=str(tmp_path))
    assert result["status"] == "success"
    assert result["command"] == "context"


def test_recover_tool_passes_explicit_current_choice(monkeypatch):
    calls = []

    def fake_invoke(args, cwd=None):
        calls.append((args, cwd))
        return {"command": "recover", "status": "success"}

    monkeypatch.setattr(server, "_invoke", fake_invoke)
    result = server.recover("v3_interrupted", "/tmp/project", True)

    assert result["status"] == "success"
    assert calls == [(
        ["recover", "v3_interrupted", "--make-current"],
        "/tmp/project",
    )]


def test_run_tool_missing_script_error(tmp_path, monkeypatch):
    from agentcad.cli import cli
    from click.testing import CliRunner

    runner = CliRunner()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTCAD_DAEMON", "1")
    runner.invoke(cli, ["init", "--name", "test_project"])

    result = _invoke(["run", "nonexistent.py", "--output", "v1"], cwd=str(tmp_path))
    assert result["status"] == "error"
    assert "not found" in result.get("message", "").lower()


def test_inspect_tool_missing_file_error():
    result = _invoke(["inspect", "/tmp/nonexistent.step"])
    assert result["_exit_code"] != 0


def test_measure_tool_missing_file_error():
    result = _invoke(["measure", "/tmp/nonexistent.step"])
    assert result["_exit_code"] != 0
    assert result["command"] == "measure"


def test_check_spec_tool_missing_file_error(tmp_path):
    """The check_spec MCP tool routes to `agentcad check-spec` and surfaces
    its structured error for a missing STEP file (a valid spec is present, so
    this reaches the file check rather than a spec-load error)."""
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"features": [{"name": "hole", "type": "cylinder",
                                  "diameter_mm": 6, "count": 1}]})
    )
    result = check_spec(str(tmp_path / "nonexistent.step"), str(spec), str(tmp_path))
    assert result["_exit_code"] != 0
    assert result["command"] == "check-spec"
    assert "not found" in result.get("message", "").lower()


def test_format_result_surfaces_exception_traceback():
    """When Click catches an unexpected exception, _invoke must surface the
    exception type and message instead of collapsing to 'No output' — that
    opacity was reported via feedback (2026-05-30) as hiding the traceback."""
    try:
        raise RuntimeError("kaboom on windows")
    except RuntimeError as exc:
        data = _format_result("", 1, exception=exc)

    assert data["status"] == "error"
    assert "kaboom on windows" in data["message"]
    assert "RuntimeError" in data["message"]
    assert data["_exit_code"] == 1


def test_format_result_no_output_without_exception():
    data = _format_result("", 1)
    assert data["message"] == "No output"
    assert data["_exit_code"] == 1


def test_format_result_parses_json_output():
    data = _format_result('{"status": "success", "command": "context"}', 0)
    assert data["status"] == "success"
    assert data["_exit_code"] == 0


def test_docs_mcp_section():
    result = _invoke(["docs", "mcp"])
    assert result["status"] == "success"
    assert ".mcp.json" in result["content"]
    assert "agentcad.mcp" in result["content"]
    assert "measure" in result["content"]


def test_run_mcp_dry_run_without_output_omits_label(monkeypatch):
    calls = []

    def fake_invoke(args, cwd=None):
        calls.append((args, cwd))
        return {"status": "success"}

    monkeypatch.setattr(server, "_invoke", fake_invoke)
    result = server.run(
        "part.py", cwd="/tmp/project", dry_run=True,
        preview=False, diff=False, view=False,
    )

    assert result["status"] == "success"
    assert calls == [(
        [
            "run", "part.py",
            "--no-preview", "--no-diff", "--no-view", "--dry-run",
        ],
        "/tmp/project",
    )]

# Workspace delivery is a separate outcome from CAD/attachment success.
def _delivery_png(tmp_path):
    import base64
    p = tmp_path / 'saved.png'
    p.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))
    return p


def test_render_returns_hash_pinned_images_and_delivers_all_views(tmp_path, monkeypatch):
    from agentcad.image_delivery import image_reference
    p = _delivery_png(tmp_path)
    second = tmp_path / 'second.png'; second.write_bytes(p.read_bytes() + b'different view')
    workspace = tmp_path / 'chat workspace'; workspace.mkdir()
    monkeypatch.setattr(server, '_invoke', lambda *a, **kw: {
        'status': 'success', 'renders': {'front': str(p), 'right': str(second)}})
    result = server.render('part.step', 'front,right', str(tmp_path), delivery_dir=str(workspace))
    assert result['status'] == 'success'
    assert len(result['image_artifacts']) == 2
    assert result['workspace_delivery']['status'] == 'copied'
    for copied in result['workspace_delivery']['files']:
        assert image_reference(copied['delivered_path'])['sha256'] == copied['sha256']


def test_render_failure_to_copy_preserves_render_and_retry_reference(tmp_path, monkeypatch):
    p = _delivery_png(tmp_path)
    calls = []
    def invoke(*args, **kwargs):
        calls.append(args)
        return {'status': 'success', 'renders': {'front': str(p)}}
    monkeypatch.setattr(server, '_invoke', invoke)
    missing = tmp_path / 'not shared'
    result = server.render('part.step', 'front', str(tmp_path), delivery_dir=str(missing))
    assert result['status'] == 'success'
    assert result['workspace_delivery']['status'] == 'failed'
    row = result['workspace_delivery']['files'][0]
    assert row['delivered_path'] is None
    assert row['retry']['tool'] == 'deliver_image'
    workspace = tmp_path / 'new chat workspace'; workspace.mkdir()
    arguments = {**row['retry']['arguments'], 'delivery_dir': str(workspace)}
    copied = server.deliver_image(**arguments)
    assert copied['status'] == 'success'
    assert copied['workspace_delivery']['files'][0]['sha256'] == row['sha256']
    assert len(calls) == 1  # retry did not invoke any CLI, renderer, or CAD operation


def test_independent_delivery_rejects_changed_hash_and_preserves_files(tmp_path):
    from agentcad.image_delivery import image_reference
    p = _delivery_png(tmp_path)
    ref = image_reference(p)
    p.write_bytes(p.read_bytes() + b'changed')
    result = server.deliver_image(file=str(p), sha256=ref['sha256'], delivery_dir=str(tmp_path), cwd=str(tmp_path))
    assert result['status'] == 'error'
    assert result['workspace_delivery']['status'] == 'failed'
    assert not list(tmp_path.glob('agentcad-*.png'))


def test_inspect_keeps_attachment_when_workspace_is_unavailable(tmp_path, monkeypatch):
    from agentcad.image_delivery import image_reference
    from mcp.types import CallToolResult
    p = _delivery_png(tmp_path); ref = image_reference(p)
    payload = {'command': 'inspect', 'status': 'success', 'image': {
        'status': 'success', 'png': str(p), 'png_sha256': ref['sha256']}}
    monkeypatch.setattr(server, '_invoke', lambda *a, **kw: payload)
    result = server.inspect('part.step', str(tmp_path), image=True, delivery_dir=str(tmp_path / 'missing'))
    assert isinstance(result, CallToolResult)
    assert [block.type for block in result.content] == ['text', 'image']
    body = json.loads(result.content[0].text)
    assert body['status'] == 'success'
    assert body['image']['status'] == 'success'
    assert body['workspace_delivery']['status'] == 'failed'


def test_inspect_delivery_with_report_is_explicitly_rejected_before_cad(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('invalid delivery mode must not run CAD')
    monkeypatch.setattr(server, '_invoke', forbidden)
    result = server.inspect('part.step', str(tmp_path), report=True, delivery_dir=str(tmp_path))
    assert result['status'] == 'error'
    assert result['reason'] == 'invalid_workspace_delivery_mode'


def test_render_workspace_parameter_and_delivery_retry_are_discoverable():
    import asyncio
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    assert 'deliver_image' in tools
    assert 'delivery_dir' in tools['inspect'].inputSchema['properties']
    assert 'delivery_dir' in tools['render'].inputSchema['properties']
    assert tools['deliver_image'].inputSchema['additionalProperties'] is False
    assert 'delivery_dir' not in tools['cloud_render'].inputSchema['properties']


def test_mcp_instructions_include_workflow_scope_and_agent_docs():
    instructions = mcp.instructions or ""
    for needle in (
        "Inspect -> Specify -> Build -> Validate -> Deliver",
        "build123d",
        "delivery_readiness.ready",
        "https://agentcad.dev/agents",
        "https://agentcad.dev/llms.txt",
        "delivery_dir",
    ):
        assert needle in instructions, f"Missing expected instruction guidance: {needle}"


def test_every_mcp_tool_declares_explicit_annotations():
    import asyncio
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    assert tools, "Expected registered MCP tools"
    for name, tool in tools.items():
        ann = tool.annotations
        assert ann is not None, f"Tool {name} is missing ToolAnnotations"
        assert ann.readOnlyHint is not None, f"Tool {name} missing readOnlyHint"
        assert ann.destructiveHint is not None, f"Tool {name} missing destructiveHint"
        assert ann.idempotentHint is not None, f"Tool {name} missing idempotentHint"
        assert ann.openWorldHint is not None, f"Tool {name} missing openWorldHint"

    for ro_name in ("docs", "context", "measure", "changes_list", "run_status", "cloud_projects", "cloud_job", "review_list", "review_show"):
        assert tools[ro_name].annotations.readOnlyHint is True, ro_name
        assert tools[ro_name].annotations.destructiveHint is False, ro_name

    for mut_name in ("run", "check_spec", "cloud_run", "cloud_inspect", "cloud_create_project", "cloud_download", "cloud_change_download", "feedback"):
        assert tools[mut_name].annotations.readOnlyHint is False, mut_name

    assert tools["check_spec"].annotations.idempotentHint is True
    assert tools["cloud_download"].annotations.idempotentHint is False
    assert tools["cloud_change_download"].annotations.idempotentHint is False

    for local_name in ("docs", "context", "measure", "run", "check_spec", "review_list"):
        assert tools[local_name].annotations.openWorldHint is False, local_name

    for ext_name in ("feedback", "cloud_projects", "cloud_billing_top_up", "cloud_run", "cloud_download", "cloud_retention_set"):
        assert tools[ext_name].annotations.openWorldHint is True, ext_name

    assert tools["cloud_retention_set"].annotations.destructiveHint is True
