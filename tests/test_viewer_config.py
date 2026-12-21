"""Unit, CLI, and MCP tests for declarative ViewerConfig and MCP review_* tools (#290)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import pytest
from build123d import Box, export_step

from agentcad import project_viewer as live
from agentcad.cli import cli
from agentcad.mcp import server
from agentcad.viewer_config import (
    SCHEMA_VERSION,
    build_viewer_config,
    normalize_viewer_config,
)


def _http_get(url: str):
    return build_opener(ProxyHandler({})).open(Request(url), timeout=3)


def _make_step(path: Path, size=(20, 15, 10)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    export_step(Box(*size), str(path))
    return path


def test_viewer_config_normalization_and_validation():
    cfg = normalize_viewer_config({
        "mode": "overlay",
        "camera": {"preset": "lower_iso"},
        "parts": {
            "focus": "lid",
            "isolated": ["lid", "lid"],
            "hidden": ["base"],
            "ghost_rest": True,
        },
        "section": {"enabled": True, "axis": "X", "offset_mm": 2.5, "flip": False},
        "panels": {"spec_open": False, "comments_open": True},
        "handoff": {
            "label": "Lid interior check",
            "note": "Check clearance at underside.",
            "selected_entity_ids": ["face_v1_001", "face_v1_001"],
        },
    })
    assert cfg["schema_version"] == SCHEMA_VERSION
    assert cfg["config_nonce"].startswith("cfg_")
    assert cfg["mode"] == "overlay"
    assert cfg["camera"] == {"preset": "lower_iso"}
    assert cfg["parts"]["isolated"] == ["lid"]
    assert cfg["section"] == {"enabled": True, "axis": "x", "offset_mm": 2.5, "flip": False}
    assert cfg["panels"] == {"spec_open": False, "comments_open": True}
    assert cfg["handoff"]["selected_entity_ids"] == ["face_v1_001"]

    explicit_cam = normalize_viewer_config({
        "camera": {"position": [10, 20, 30], "target": [0, 0, 0]},
    })
    assert explicit_cam["camera"] == {"position": [10.0, 20.0, 30.0], "target": [0.0, 0.0, 0.0]}

    with pytest.raises(ValueError, match="Allowed keys:.*isolated"):
        normalize_viewer_config({"parts": {"isolate": ["lid"]}})

    for bad in (
        {"unknown_field": 1},
        {"schema_version": 2},
        {"mode": "bogus"},
        {"camera": {"preset": "diagonal"}},
        {"camera": {"preset": "top", "position": [1, 2, 3], "target": [0, 0, 0]}},
        {"camera": {"position": [1, 2, 3]}},
        {"camera": {"position": [True, 0, 0], "target": [0, 0, 0]}},
        {"camera": {"position": [float("nan"), 0, 0], "target": [0, 0, 0]}},
        {"parts": {"ghost_rest": "yes"}},
        {"section": {"axis": "w"}},
        {"panels": {"comments_open": "true"}},
        {"handoff": {"selected_entity_ids": [""]}},
    ):
        with pytest.raises(ValueError):
            normalize_viewer_config(bad)


def test_cli_viewer_configure_and_view_embed_viewer_config(runner, isolated_dir, monkeypatch):
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    try:
        assert runner.invoke(cli, ["init", "--name", "cfg-cli", "--no-agent-setup"]).exit_code == 0

        # Configuring before any build/view must fail cleanly.
        no_viewer = runner.invoke(cli, ["viewer", "configure", "--camera", "bottom", "--no-open"])
        assert no_viewer.exit_code == 1
        assert "No completed project viewer" in json.loads(no_viewer.stdout)["message"]

        (isolated_dir / "model.py").write_text(
            'show_object(Box(30, 20, 6), id="base", name="Base")\n'
            'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
        )
        run_res = runner.invoke(cli, ["run", "model.py", "--label", "v1", "--no-preview", "--no-diff", "--no-daemon"])
        assert run_res.exit_code == 0, run_res.output
        run_data = json.loads(run_res.stdout)
        assert run_data["viewer_capabilities"]["configurable"] is True
        assert run_data["context"]["version"] == 1
        assert run_data["context"]["project_root"] == str(isolated_dir.resolve())

        # `agentcad viewer configure` persists viewer_config and exposes it on /state and `viewer status`.
        cfg_res = runner.invoke(
            cli,
            [
                "viewer", "configure",
                "--camera", "bottom",
                "--isolate", "lid",
                "--ghost-rest",
                "--comments-open",
                "--label", "Lid check",
                "--note", "Inspect inner cavity",
                "--entity-id", "face_v1_001",
                "--no-open",
            ],
        )
        assert cfg_res.exit_code == 0, cfg_res.output
        cfg_data = json.loads(cfg_res.stdout)
        assert cfg_data["viewer_capabilities"]["configurable"] is True
        assert "parts" in cfg_data["viewer_capabilities"]["available_modes"]
        assert cfg_data["context"]["version"] == 1
        assert cfg_data["context"]["label"] == "v1"
        assert cfg_data["context"]["selected_ids"] == ["face_v1_001"]
        vc = cfg_data["viewer_config"]
        assert vc["camera"] == {"preset": "bottom"}
        assert vc["parts"]["isolated"] == ["lid"]
        assert vc["parts"]["ghost_rest"] is True
        assert vc["panels"] == {"comments_open": True}
        assert vc["handoff"]["label"] == "Lid check"
        assert vc["handoff"]["note"] == "Inspect inner cavity"

        status_res = runner.invoke(cli, ["viewer", "status"])
        assert status_res.exit_code == 0, status_res.output
        status_data = json.loads(status_res.stdout)
        assert status_data["viewer_config"]["config_nonce"] == vc["config_nonce"]

        token = live.project_token(isolated_dir)
        port = status_data["port"]
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=probe") as resp:
            state = json.loads(resp.read().decode("utf-8"))
        assert state["viewer_config"]["config_nonce"] == vc["config_nonce"]

        # Resetting clears viewer_config cleanly.
        reset_res = runner.invoke(cli, ["viewer", "configure", "--reset-config", "--no-open"])
        assert reset_res.exit_code == 0, reset_res.output
        assert json.loads(reset_res.stdout)["viewer_config"] is None

        # `agentcad view <step> --camera ...` embeds VIEWER_CONFIG in the HTML and reports context.
        step_path = run_data["outputs"]["step"]
        view_res = runner.invoke(
            cli,
            [
                "view", step_path,
                "--camera", "lower_iso",
                "--comments-open",
                "--label", "Underside",
                "--note", "Check wall thickness",
                "--entity-id", "face_v1_007",
            ],
        )
        assert view_res.exit_code == 0, view_res.output
        view_data = json.loads(view_res.stdout)
        assert view_data["viewer_config"]["camera"] == {"preset": "lower_iso"}
        assert view_data["context"]["selected_ids"] == ["face_v1_007"]
        html = Path(view_data["snapshot"]).read_text(encoding="utf-8")
        assert view_data["viewer_config"]["config_nonce"] in html
        assert '"preset": "lower_iso"' in html

        # `agentcad parts view ... --camera ...` embeds VIEWER_CONFIG too.
        parts_res = runner.invoke(
            cli,
            ["parts", "view", "v1", "--isolate", "lid", "--ghost-rest", "--camera", "top", "--no-open"],
        )
        assert parts_res.exit_code == 0, parts_res.output
        parts_data = json.loads(parts_res.stdout)
        assert parts_data["viewer_config"]["camera"] == {"preset": "top"}
        assert parts_data["viewer_config"]["parts"]["isolated"] == ["lid"]

        # `agentcad inspect` includes context + direct canonical viewer_handoff.
        inspect_res = runner.invoke(cli, ["inspect", step_path])
        assert inspect_res.exit_code == 0, inspect_res.output
        inspect_data = json.loads(inspect_res.stdout)
        assert inspect_data["context"]["project_root"] == str(isolated_dir.resolve())
        assert inspect_data["context"]["version"] == 1

        entity_id = run_data["geometry_manifest"]["sample_ids"]["face"]
        entity_res = runner.invoke(cli, ["inspect", step_path, "--id", entity_id])
        assert entity_res.exit_code == 0, entity_res.output
        entity_data = json.loads(entity_res.stdout)
        assert entity_data["context"]["selected_ids"] == [entity_id]
        assert entity_data["viewer_handoff"]["mcp"]["tool"] == "view"
        assert entity_data["viewer_handoff"]["mcp"]["arguments"]["cwd"] == str(isolated_dir.resolve())
        assert entity_id in entity_data["viewer_handoff"]["command"]
    finally:
        live.stop_service()


def test_mcp_review_and_viewer_config_tools_closed_contracts_and_roundtrip(
    isolated_dir, monkeypatch
):
    """All 7 local MCP review_* tools plus viewer/view config work end-to-end,
    including with explicit build_dir, and enforce closed additionalProperties."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda url: True)

    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    expected = {
        "viewer",
        "view",
        "review_list",
        "review_show",
        "review_comment",
        "review_reply",
        "review_mark_addressed",
        "review_resolve",
        "review_reopen",
    }
    for name in expected:
        assert name in tools, f"Missing MCP tool: {name}"
        assert tools[name].inputSchema.get("additionalProperties") is False

    # Closed contract rejects unknown kwargs.
    with pytest.raises(ValueError, match="Invalid review_list arguments"):
        asyncio.run(server.mcp.call_tool("review_list", {"cwd": str(isolated_dir), "bogus": 1}))
    with pytest.raises(ValueError, match="Invalid viewer arguments"):
        asyncio.run(server.mcp.call_tool("viewer", {"cwd": str(isolated_dir), "bogus": 1}))

    # Full round-trip inside an explicit build_dir so --build-dir ordering on
    # the `review` Click group is verified end-to-end.
    build_dir = "custom_build"
    try:
        init_res = server._invoke(["init", "--name", "mcp-review", "--build-dir", build_dir, "--no-agent-setup"], cwd=str(isolated_dir))
        assert init_res["status"] == "success", init_res
        (isolated_dir / "model.py").write_text(
            'show_object(Box(30, 20, 6), id="base", name="Base")\n'
            'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
        )
        run1 = server.run(
            "model.py",
            cwd=str(isolated_dir),
            output="v1",
            preview=False,
            diff=False,
            view=True,
            build_dir=build_dir,
        )
        assert run1["status"] == "success", run1

        # Configure the live viewer over MCP.
        cfg = server.viewer(
            cwd=str(isolated_dir),
            action="configure",
            build_dir=build_dir,
            open_browser=False,
            config={
                "camera": {"preset": "lower_iso"},
                "parts": {"isolated": ["lid"], "ghost_rest": True},
                "panels": {"comments_open": True},
                "handoff": {"label": "MCP check", "note": "Verify underside clearance"},
            },
        )
        assert cfg["status"] == "success", cfg
        assert cfg["viewer_config"]["camera"] == {"preset": "lower_iso"}
        assert cfg["viewer_config"]["handoff"]["label"] == "MCP check"

        # Open a view with config over MCP (without spawning a browser window).
        step_path = run1["outputs"]["step"]
        viewed = server.view(
            file=step_path,
            cwd=str(isolated_dir),
            build_dir=build_dir,
            open_browser=False,
            config={"camera": {"preset": "bottom"}, "handoff": {"note": "Bottom view"}},
        )
        assert viewed["status"] == "success", viewed
        assert viewed["viewer_config"]["camera"] == {"preset": "bottom"}
        assert viewed["project_viewer"]["opened"] is False

        # Exercise all 7 MCP review_* tools against build_dir, including [x, y, z] list point_mm.
        created = server.review_comment(
            message="Increase lid wall to 3mm",
            part_id="lid",
            cwd=str(isolated_dir),
            point_mm=[-1.0, 2.0, 8.0],
            build_dir=build_dir,
        )
        assert created["status"] == "success", created
        assert created["comment"]["anchor"]["point_mm"] == [-1.0, 2.0, 8.0]
        cid = created["comment"]["id"]

        listed = server.review_list(cwd=str(isolated_dir), status="open", build_dir=build_dir)
        assert listed["status"] == "success"
        assert listed["count"] == 1
        assert listed["comments"][0]["id"] == cid

        shown = server.review_show(comment_id=cid, cwd=str(isolated_dir), build_dir=build_dir)
        assert shown["status"] == "success"
        assert shown["comment"]["text"] == "Increase lid wall to 3mm"

        replied = server.review_reply(
            comment_id=cid,
            message="Will thicken wall in v2",
            cwd=str(isolated_dir),
            version="1",
            build_dir=build_dir,
        )
        assert replied["status"] == "success"
        assert len(replied["comment"]["replies"]) == 1

        run2 = server.run(
            "model.py",
            cwd=str(isolated_dir),
            output="v2",
            preview=False,
            diff=False,
            view=False,
            build_dir=build_dir,
        )
        assert run2["status"] == "success", run2

        addressed = server.review_mark_addressed(
            comment_id=cid,
            version="2",
            cwd=str(isolated_dir),
            message="Thickened in v2",
            build_dir=build_dir,
        )
        assert addressed["status"] == "success"
        assert addressed["comment"]["status"] == "addressed"
        assert addressed["comment"]["addressed_in"] == 2

        resolved = server.review_resolve(
            comment_id=cid,
            cwd=str(isolated_dir),
            message="Confirmed",
            version="2",
            build_dir=build_dir,
        )
        assert resolved["status"] == "success"
        assert resolved["comment"]["status"] == "resolved"

        reopened = server.review_reopen(
            comment_id=cid,
            cwd=str(isolated_dir),
            message="Re-checking fillet radius",
            build_dir=build_dir,
        )
        assert reopened["status"] == "success"
        assert reopened["comment"]["status"] == "open"
    finally:
        # Stop configured build_dir's viewer service.
        server.viewer(cwd=str(isolated_dir), action="stop", build_dir=build_dir)


def test_retained_revision_viewer_config_is_scoped_and_no_open_keeps_live_url(
    runner, isolated_dir, monkeypatch
):
    """PR 2 review #3: view r_<id> --experimental-changes scopes viewer_config strictly
    to that pinned revision (no project-wide leak) and --no-open returns a live HTTP URL."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    try:
        assert runner.invoke(cli, ["init", "--name", "scoped-rev", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "part.py").write_text("show_object(Box(20, 20, 10))\n")
        acc = runner.invoke(
            cli,
            ["run", "part.py", "--label", "base", "--no-preview", "--no-diff", "--no-view", "--no-daemon", "--experimental-changes"],
        )
        assert acc.exit_code == 0, acc.output
        rev_acc = json.loads(acc.stdout)["change"]["revision_id"]

        (isolated_dir / "part.py").write_text("show_object(Box(24, 20, 10))\n")
        stg = runner.invoke(
            cli,
            ["run", "part.py", "--label", "staged", "--stage", "--no-preview", "--no-diff", "--no-view", "--no-daemon", "--experimental-changes"],
        )
        assert stg.exit_code == 0, stg.output
        rev_stg = json.loads(stg.stdout)["change"]["revision_id"]

        # Service was NOT started by --no-view runs; `view r_<staged> --no-open` must still
        # return a canonical live HTTP URL with comments_enabled=True and scoped viewer_config.
        viewed = runner.invoke(
            cli,
            [
                "view", rev_stg, "--experimental-changes", "--no-open",
                "--camera", "bottom", "--label", "Staged check", "--note", "Only for staged",
            ],
        )
        assert viewed.exit_code == 0, viewed.output
        vdata = json.loads(viewed.stdout)
        assert vdata["url"].startswith("http://127.0.0.1:")
        assert f"?revision={rev_stg}" in vdata["url"]
        assert vdata["project_viewer"]["comments_enabled"] is True
        assert vdata["project_viewer"]["opened"] is False
        assert vdata["viewer_config"]["camera"] == {"preset": "bottom"}

        token = live.project_token(isolated_dir)
        port = live.service_status()["port"]
        # Pinned rev_stg sees its scoped viewer_config.
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=pin-stg&revision={rev_stg}") as resp:
            stg_state = json.loads(resp.read().decode("utf-8"))
        assert stg_state["viewer_config"]["config_nonce"] == vdata["viewer_config"]["config_nonce"]

        # Unpinned working tab and another pinned revision must NOT inherit rev_stg's config.
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=working") as resp:
            working_state = json.loads(resp.read().decode("utf-8"))
        assert working_state.get("viewer_config") is None

        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=pin-acc&revision={rev_acc}") as resp:
            acc_state = json.loads(resp.read().decode("utf-8"))
        assert acc_state.get("viewer_config") is None

        # Re-viewing rev_stg without config clears its scoped config.
        cleared = runner.invoke(cli, ["view", rev_stg, "--experimental-changes", "--no-open"])
        assert cleared.exit_code == 0, cleared.output
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=pin-stg&revision={rev_stg}") as resp:
            stg_state_after = json.loads(resp.read().decode("utf-8"))
        assert stg_state_after.get("viewer_config") is None
    finally:
        live.stop_service()


def test_inspect_entity_handoff_from_subdirectory_is_callable_in_mcp_view(
    runner, isolated_dir, monkeypatch
):
    """PR 2 review #4: inspect --id invoked from a subdirectory emits an MCP view
    handoff whose `file` resolves cleanly relative to `cwd` (`project_root`)."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    try:
        assert runner.invoke(cli, ["init", "--name", "subdir-handoff", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "part.py").write_text("show_object(Box(20, 20, 10))\n")
        run_res = runner.invoke(cli, ["run", "part.py", "--label", "v1", "--no-preview", "--no-diff", "--no-view", "--no-daemon"])
        assert run_res.exit_code == 0, run_res.output
        run_data = json.loads(run_res.stdout)
        step_rel = run_data["outputs"]["step"]
        face_id = run_data["geometry_manifest"]["sample_ids"]["face"]

        subdir = isolated_dir / "sub"
        subdir.mkdir()
        monkeypatch.chdir(subdir)
        insp = runner.invoke(cli, ["inspect", f"../{step_rel}", "--id", face_id])
        assert insp.exit_code == 0, insp.output
        insp_data = json.loads(insp.stdout)
        mcp_args = insp_data["viewer_handoff"]["mcp"]["arguments"]
        assert mcp_args["cwd"] == str(isolated_dir.resolve())
        assert not mcp_args["file"].startswith("..")

        viewed = server.view(**mcp_args, open_browser=False)
        assert viewed["status"] == "success", viewed
        assert viewed["context"]["selected_ids"] == [face_id]
    finally:
        live.stop_service()
