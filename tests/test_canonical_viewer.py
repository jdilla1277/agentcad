"""Unit and CLI tests for the canonical live viewer, auto-init, and retained-revision comments (#290, #328)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest
from build123d import Box, export_step

from agentcad import project_viewer as live
from agentcad.cli import cli
from agentcad.reviews import create_comment, list_comments


def _make_step(path: Path, size=(20, 15, 10)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    export_step(Box(*size), str(path))
    return path


def _http_get(url: str, headers: dict | None = None):
    req = Request(url, headers=headers or {})
    return build_opener(ProxyHandler({})).open(req, timeout=5)


def test_view_auto_initializes_once_and_routes_through_live_http(runner, isolated_dir, monkeypatch):
    """Viewing a loose STEP outside an initialized project bootstraps once and serves live HTTP."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    step = _make_step(isolated_dir / "references" / "holder.step")
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)

    try:
        # Bad input must NOT auto-initialize the directory.
        bad = runner.invoke(cli, ["view", "missing.step"])
        assert bad.exit_code == 1
        assert not (isolated_dir / "agentcad.json").exists()

        # First valid view auto-initializes the project and opens canonical HTTP URL.
        first = runner.invoke(cli, ["view", str(step)])
        assert first.exit_code == 0, first.output
        data = json.loads(first.stdout)
        assert data["project_initialized"] is True
        assert (isolated_dir / "agentcad.json").is_file()
        assert data["url"].startswith("http://127.0.0.1:")
        assert "?view=" not in data["url"]
        assert "?view=" in data["project_viewer"]["pinned_url"]
        assert data["snapshot_url"].startswith("file://")
        assert data["project_viewer"]["comments_enabled"] is True
        assert data["viewer_capabilities"]["canonical"] is True
        assert data["viewer_capabilities"]["comments_enabled"] is True
        assert opened[-1] == data["url"]

        # Direct HTTP view artifact is served and carries exact ?view= live_url for offline fallback.
        direct_url = data["project_viewer"]["direct_url"]
        pinned_url = data["project_viewer"]["pinned_url"]
        with _http_get(direct_url) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
        assert "offline-snapshot-banner" in html
        assert pinned_url in html

        # Second view reuses the existing initialized project without re-initializing.
        second = runner.invoke(cli, ["view", str(step)])
        assert second.exit_code == 0, second.output
        data2 = json.loads(second.stdout)
        assert "project_initialized" not in data2
        assert data2["url"].startswith("http://127.0.0.1:")
    finally:
        live.stop_service()


def test_view_on_recorded_version_enriches_parts_and_preview(runner, isolated_dir, monkeypatch):
    """`agentcad view v1/output.step` must not strip recorded parts or context."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    try:
        assert runner.invoke(cli, ["init", "--name", "parts-enrich", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "model.py").write_text(
            'show_object(Box(30, 20, 5), id="base", name="Base")\n'
            'show_object(Pos(0, 0, 5) * Box(10, 10, 6), id="lid", name="Lid")\n'
        )
        run_res = runner.invoke(cli, ["run", "model.py", "--label", "assy", "--no-preview", "--no-diff", "--no-view", "--no-daemon"])
        assert run_res.exit_code == 0, run_res.output
        step_path = json.loads(run_res.stdout)["outputs"]["step"]

        view_res = runner.invoke(cli, ["view", step_path])
        assert view_res.exit_code == 0, view_res.output
        payload = json.loads(view_res.stdout)
        assert payload["url"].startswith("http://127.0.0.1:")
        assert payload["viewer_capabilities"]["comments_enabled"] is True
        assert "parts" in payload["viewer_capabilities"]["available_modes"]
        assert payload["context"]["version"] == 1
        with _http_get(payload["project_viewer"]["direct_url"]) as resp:
            html = resp.read().decode("utf-8")
        assert '"id": "lid"' in html
        assert '"id": "base"' in html
    finally:
        live.stop_service()


def test_canonical_view_route_rejects_tampered_bytes_and_bad_tokens(runner, isolated_dir, monkeypatch):
    """Canonical /views/<id>/viewer.html enforces integrity and token authorization."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    step = _make_step(isolated_dir / "part.step")
    try:
        res = runner.invoke(cli, ["view", str(step)])
        assert res.exit_code == 0, res.output
        data = json.loads(res.stdout)
        direct_url = data["project_viewer"]["direct_url"]
        view_id = data["project_viewer"]["view_id"]

        # Tampering with the stored view HTML triggers 503 integrity failure.
        stored = isolated_dir / ".agentcad" / "views" / f"{view_id}.html"
        stored.write_text("tampered", encoding="utf-8")
        with pytest.raises(HTTPError) as exc:
            _http_get(direct_url)
        assert exc.value.code == 503

        # Review endpoint still rejects missing/invalid review capability token.
        token = live.project_token(isolated_dir)
        port = live.service_status()["port"]
        with pytest.raises(HTTPError) as exc:
            _http_get(
                f"http://127.0.0.1:{port}/projects/{token}/review/comments",
                headers={"X-AgentCAD-Review-Token": "0" * 64},
            )
        assert exc.value.code == 403
    finally:
        live.stop_service()


def test_reviews_validate_and_persist_retained_revision_identity(runner, isolated_dir):
    """Reviews persist exact source_revision/source_receipt_sha256 and support retained revisions."""
    assert runner.invoke(cli, ["init", "--name", "rev-comments", "--no-agent-setup"]).exit_code == 0
    rev_id = "r_" + "a" * 32
    receipt_sha = "b" * 64
    comment = create_comment(
        isolated_dir,
        {
            "text": "Check underside clearance",
            "source_version": None,
            "source_revision": rev_id,
            "source_receipt_sha256": receipt_sha,
            "source_label": "lid-v2",
            "target": {"model": "a", "scope": "current", "source_model": "a", "part_id": None},
            "anchor": {"kind": "surface", "point_mm": [1.0, 2.0, 3.0], "normal": [0.0, 0.0, 1.0]},
            "view": {"mode": "spec"},
        },
        status="open",
    )
    assert comment["source_revision"] == rev_id
    assert comment["source_receipt_sha256"] == receipt_sha
    assert list_comments(isolated_dir)[0]["source_revision"] == rev_id

    # Invalid revision/hash formats are rejected.
    with pytest.raises(ValueError, match="source_revision"):
        create_comment(
            isolated_dir,
            {
                "text": "bad rev",
                "source_revision": "not-a-revision",
                "anchor": {"kind": "view", "screen": [0.5, 0.5]},
            },
        )
    with pytest.raises(ValueError, match="source_receipt_sha256"):
        create_comment(
            isolated_dir,
            {
                "text": "bad hash",
                "source_receipt_sha256": "xyz",
                "anchor": {"kind": "view", "screen": [0.5, 0.5]},
            },
        )


def test_retained_revision_view_returns_canonical_url_and_review_context(runner, isolated_dir, monkeypatch):
    """`agentcad view r_<id> --experimental-changes` returns canonical HTTP url and viewer_context."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    try:
        assert runner.invoke(cli, ["init", "--name", "exp-view", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "model.py").write_text('show_object(Box(30, 20, 8), id="lid")\n')
        staged = runner.invoke(
            cli,
            ["run", "model.py", "--label", "domed-lid", "--stage", "--experimental-changes", "--no-preview", "--no-diff", "--no-view", "--no-daemon"],
        )
        assert staged.exit_code == 0, staged.output
        revision_id = json.loads(staged.stdout)["change"]["revision_id"]

        viewed = runner.invoke(cli, ["view", revision_id, "--experimental-changes"])
        assert viewed.exit_code == 0, viewed.output
        payload = json.loads(viewed.stdout)
        assert payload["url"].startswith("http://127.0.0.1:")
        assert f"?revision={revision_id}" in payload["url"]
        assert payload["snapshot_url"].startswith("file://")
        assert payload["viewer_capabilities"]["comments_enabled"] is True

        # Embedded viewer HTML has exact revision_id in VIEWER_CONTEXT.
        html = Path(payload["snapshot"]).read_text(encoding="utf-8")
        assert f'"revision_id": "{revision_id}"' in html

        # Agent can mark a comment addressed with a retained revision ID too.
        comment = create_comment(
            isolated_dir,
            {
                "text": "Make wall 3mm",
                "source_revision": revision_id,
                "source_label": "domed-lid",
                "anchor": {"kind": "view", "screen": [0.5, 0.5]},
            },
            status="open",
        )
        addressed = runner.invoke(
            cli,
            ["review", "mark-addressed", comment["id"], "--version", revision_id, "--message", "Updated wall"],
        )
        assert addressed.exit_code == 0, addressed.output
        assert json.loads(addressed.stdout)["comment"]["addressed_in"] == revision_id
    finally:
        live.stop_service()


def test_view_respects_build_dir_recovery_and_corrupt_manifest(runner, isolated_dir, monkeypatch):
    """`ensure_project_for_view()` must not bypass --build-dir recovery or ignore corrupt manifests."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    assert runner.invoke(cli, ["init", "--name", "real-project", "--no-agent-setup"]).exit_code == 0
    step = _make_step(isolated_dir / "part.step")

    # Mistaken --build-dir must fail with build_root_not_initialized + use_existing_project recovery
    # and must NOT create a rogue manifest or split review store.
    mistaken = isolated_dir / "mistaken"
    res = runner.invoke(cli, ["view", str(step), "--build-dir", str(mistaken)])
    assert res.exit_code == 1
    err = json.loads(res.stdout)
    assert err["reason"] == "build_root_not_initialized"
    assert err["recovery"]["action"] == "use_existing_project"
    assert not mistaken.exists()

    # Corrupt manifest in the active project must fail with invalid_manifest.
    (isolated_dir / "agentcad.json").write_text("{corrupt json", encoding="utf-8")
    corrupt = runner.invoke(cli, ["view", str(step)])
    assert corrupt.exit_code == 1
    assert json.loads(corrupt.stdout)["reason"] == "invalid_manifest"


def test_pinned_heartbeats_do_not_satisfy_open_and_unpinned_tabs_reuse(runner, isolated_dir, monkeypatch):
    """Pinned ?view=/?version= heartbeats never satisfy /open; unpinned tabs reuse across view and run."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    step = _make_step(isolated_dir / "part.step")
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    try:
        first = runner.invoke(cli, ["view", str(step)])
        assert first.exit_code == 0, first.output
        data = json.loads(first.stdout)
        view_id = data["project_viewer"]["view_id"]
        token = live.project_token(isolated_dir)
        port = live.service_status()["port"]

        # Wait out the 5s open claim? Instead release claim explicitly by sending a pinned heartbeat
        # after clearing claims via /release, then verify /open still returns reused=False.
        config = live.configuration()
        live.request(config, "release", {"project": token})
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=pinned-client&view={view_id}") as resp:
            assert resp.status == 200
            state = json.loads(resp.read().decode("utf-8"))
        assert state["pinned_view"]["view_id"] == view_id

        # Pinned heartbeat must NOT count as a live-following client for /open.
        claim_after_pinned = live.request(config, "open", {"project": token})
        assert claim_after_pinned["reused"] is False
        live.request(config, "release", {"project": token})

        # Unpinned heartbeat MUST count as a live-following client for both open_view and open_project.
        with _http_get(f"http://127.0.0.1:{port}/projects/{token}/state?client=live-client") as resp:
            assert resp.status == 200
            live_state = json.loads(resp.read().decode("utf-8"))
        assert live_state["latest"]["view_id"] == view_id

        second = runner.invoke(cli, ["view", str(step)])
        assert second.exit_code == 0, second.output
        second_data = json.loads(second.stdout)
        assert second_data["project_viewer"]["reused"] is True
        assert second_data["project_viewer"]["opened"] is False
    finally:
        live.stop_service()


def test_initial_build_and_parts_view_offline_snapshots_embed_scoped_live_urls(runner, isolated_dir, monkeypatch):
    """Fresh v1/viewer.html embeds ?version=1 live_url; parts view embeds ?view=<id> live_url."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "fresh-runtime"))
    try:
        assert runner.invoke(cli, ["init", "--name", "offline-links", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "model.py").write_text(
            'show_object(Box(30, 20, 6), id="base", name="Base")\n'
            'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
        )
        v1 = runner.invoke(cli, ["run", "model.py", "--label", "first", "--no-preview", "--no-diff", "--no-daemon"])
        assert v1.exit_code == 0, v1.output
        v1_data = json.loads(v1.stdout)
        v1_html = (isolated_dir / v1_data["viewer"]).read_text(encoding="utf-8")
        assert f"{v1_data['project_viewer']['url']}?version=1" in v1_html

        parts_res = runner.invoke(
            cli, ["parts", "view", "first", "--isolate", "lid", "--ghost-rest", "--no-open"]
        )
        assert parts_res.exit_code == 0, parts_res.output
        parts_data = json.loads(parts_res.stdout)
        pinned_url = parts_data["project_viewer"]["pinned_url"]
        assert "?view=" in pinned_url
        parts_html = (isolated_dir / parts_data["review_viewer"]).read_text(encoding="utf-8")
        assert pinned_url in parts_html
    finally:
        live.stop_service()


def test_diff_visual_loose_steps_auto_initializes_and_respects_build_dir_recovery(
    runner, isolated_dir, monkeypatch
):
    """`diff a.step b.step --visual` bootstraps agentcad.json so review CLI works,
    and preserves build_root_not_initialized protection for mistaken --build-dir."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    step_a = _make_step(isolated_dir / "a.step", size=(20, 15, 10))
    step_b = _make_step(isolated_dir / "b.step", size=(30, 18, 12))
    assert not (isolated_dir / "agentcad.json").exists()
    try:
        res = runner.invoke(cli, ["diff", str(step_a), str(step_b), "--visual", "--no-daemon"])
        assert res.exit_code == 0, res.output
        data = json.loads(res.stdout)
        assert data["project_initialized"] is True
        assert data["visual"]["project_initialized"] is True
        assert data["visual"]["url"].startswith("http://127.0.0.1:")
        assert data["visual"]["viewer_capabilities"]["comments_enabled"] is True
        assert (isolated_dir / "agentcad.json").is_file()

        listed = runner.invoke(cli, ["review", "list"])
        assert listed.exit_code == 0, listed.output
        listed_data = json.loads(listed.stdout)
        assert listed_data["status"] == "success"
        assert listed_data["count"] == 0

        # Mistaken --build-dir inside an initialized project must fail cleanly
        # before creating the directory.
        mistaken = isolated_dir / "mistaken"
        bad = runner.invoke(
            cli,
            ["diff", str(step_a), str(step_b), "--visual", "--no-daemon", "--build-dir", str(mistaken)],
        )
        assert bad.exit_code != 0
        payload = json.loads(bad.stdout)
        assert payload["reason"] == "build_root_not_initialized"
        assert payload["recovery"]["action"] == "use_existing_project"
        assert not mistaken.exists()
    finally:
        live.stop_service()


def test_view_recorded_version_step_preserves_named_part_glb(runner, isolated_dir, monkeypatch):
    """`agentcad view vN/output.step` must reuse the recorded version's named output.glb
    (preserving Part control node names) rather than overwriting it with unnamed SOLID meshes,
    and also recover named part nodes when run used --no-view."""
    import struct

    def _glb_node_names(glb_path: Path) -> list[str]:
        raw = glb_path.read_bytes()
        length = struct.unpack_from("<I", raw, 12)[0]
        gltf = json.loads(raw[20 : 20 + length])
        return [n.get("name") for n in gltf.get("nodes", []) if n.get("name")]

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda _url: True)
    try:
        assert runner.invoke(cli, ["init", "--name", "glb-preserve", "--no-agent-setup"]).exit_code == 0
        (isolated_dir / "lid.py").write_text(
            'show_object(Box(30, 20, 6), id="base", name="Base", part_of="body", options={"color": "#336699"})\n'
            'show_object(Pos(0, 0, 10) * Box(12, 12, 8), id="lid", name="Lid", options={"color": "#cc5544"})\n'
        )
        # 1. Normal run creates named output.glb; viewing output.step must preserve it untouched.
        v1 = runner.invoke(cli, ["run", "lid.py", "--label", "with-glb", "--no-preview", "--no-diff", "--no-daemon"])
        assert v1.exit_code == 0, v1.output
        v1_data = json.loads(v1.stdout)
        v1_glb = isolated_dir / v1_data["viewer_glb"]
        v1_step = isolated_dir / v1_data["outputs"]["step"]
        bytes_before = v1_glb.read_bytes()
        assert {"base", "lid"}.issubset(set(_glb_node_names(v1_glb)))

        viewed = runner.invoke(cli, ["view", str(v1_step), "--no-open"])
        assert viewed.exit_code == 0, viewed.output
        assert v1_glb.read_bytes() == bytes_before
        assert {"base", "lid"}.issubset(set(_glb_node_names(v1_glb)))

        # 2. run --no-view skips output.glb; subsequent view output.step recovers named part nodes
        #    including multi-solid Compound parts via saved_render_parts().
        (isolated_dir / "lid.py").write_text(
            'from build123d import Compound\n'
            'show_object(Box(34, 20, 6), id="base", name="Base", part_of="body", options={"color": "#336699"})\n'
            'show_object(Pos(0, 0, 10) * Box(12, 12, 8), id="lid", name="Lid", options={"color": "#cc5544"})\n'
            'rails = Compound([Pos(-10, 0, 18) * Box(3, 12, 4), Pos(10, 0, 18) * Box(3, 12, 4)])\n'
            'show_object(rails, id="rails", name="Rails")\n'
        )
        v2 = runner.invoke(
            cli, ["run", "lid.py", "--label", "no-glb", "--no-preview", "--no-diff", "--no-view", "--no-daemon"]
        )
        assert v2.exit_code == 0, v2.output
        v2_data = json.loads(v2.stdout)
        v2_step = isolated_dir / v2_data["outputs"]["step"]
        v2_glb = v2_step.with_suffix(".glb")
        assert not v2_glb.exists()

        viewed2 = runner.invoke(cli, ["view", str(v2_step), "--no-open"])
        assert viewed2.exit_code == 0, viewed2.output
        assert v2_glb.is_file()
        assert {"base", "lid", "rails"}.issubset(set(_glb_node_names(v2_glb)))

        # 3. Two-model diff view embeds part_changes (Current vs. Previous), full Previous part
        #    metadata (color/part_of/connection), favicon, and Okabe-Ito Blue/Orange overlay tint.
        diff_view = runner.invoke(cli, ["view", str(v1_step), str(v2_step), "--overlay", "--no-open"])
        assert diff_view.exit_code == 0, diff_view.output
        diff_payload = json.loads(diff_view.stdout)
        assert "parts" in diff_payload["viewer_capabilities"]["available_modes"]
        diff_html = Path(diff_payload["snapshot"]).read_text(encoding="utf-8")
        assert '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,' in diff_html
        assert "#0072b2" in diff_html and "#e69f00" in diff_html
        assert '"summary": "1 added \\u00b7 1 changed"' in diff_html or '"1 added' in diff_html
        assert '"rails"' in diff_html
        prev_marker = "const PREVIOUS_PARTS = "
        prev_line = diff_html.split(prev_marker, 1)[1].split(";\n", 1)[0]
        prev_parts = json.loads(prev_line)
        prev_by_id = {p["id"]: p for p in prev_parts}
        assert prev_by_id["base"]["color"] == "#336699"
        assert prev_by_id["base"]["part_of"] == "body"

        # 4. One-sided diff (recorded named-part version vs loose STEP) still exposes Parts mode
        #    in both viewer_capabilities and embedded part_changes.
        loose_step = isolated_dir / "loose_candidate.step"
        loose_step.write_bytes(v1_step.read_bytes())
        one_sided = runner.invoke(cli, ["view", str(v1_step), str(loose_step), "--no-open"])
        assert one_sided.exit_code == 0, one_sided.output
        one_sided_payload = json.loads(one_sided.stdout)
        assert "parts" in one_sided_payload["viewer_capabilities"]["available_modes"]
        one_sided_html = Path(one_sided_payload["snapshot"]).read_text(encoding="utf-8")
        assert '"summary": "2 removed"' in one_sided_html
    finally:
        live.stop_service()
