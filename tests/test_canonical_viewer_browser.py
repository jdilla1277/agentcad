"""Browser verification for canonical live viewer commenting (#290, #328)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from build123d import Box, Pos, export_step

from agentcad import project_viewer as live
from agentcad.cli import cli
from agentcad.reviews import list_comments


def _invoke(runner, *args, code=0):
    result = runner.invoke(cli, list(args))
    assert result.exit_code == code, (result.stdout, result.exception)
    return json.loads(result.stdout)


def _wait_for_active_frame(page):
    page.wait_for_function(
        "() => { const f = document.querySelector('iframe:not(.pending)'); "
        "return Boolean(f && f.contentWindow && f.contentWindow.agentcadViewer?.debugState().ready); }",
        timeout=60000,
    )
    return page.locator("iframe:not(.pending)").element_handle().content_frame()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_retained_revision_supports_live_comments_without_mutating_acceptance(
    engine, runner, isolated_dir, monkeypatch
):
    """#328: Retained revisions inside the live viewer enable Comments with exact revision binding."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "retained-comments", "--no-agent-setup")
    script = isolated_dir / "model.py"
    script.write_text('show_object(Box(40, 30, 10), id="lid", name="Lid")\n')

    accepted = _invoke(
        runner, "run", "model.py", "--label", "v1",
        "--experimental-changes", "--no-preview", "--no-view", "--no-diff", "--no-daemon",
    )["change"]["revision_id"]

    script.write_text('show_object(Box(46, 30, 12), id="lid", name="Lid")\n')
    staged_res = _invoke(
        runner, "run", "model.py", "--label", "v2-candidate",
        "--stage", "--experimental-changes", "--no-preview", "--no-view", "--no-diff", "--no-daemon",
    )
    staged = staged_res["change"]["revision_id"]
    viewed = _invoke(runner, "view", staged, "--experimental-changes")
    url = viewed["url"]
    assert url.startswith("http://127.0.0.1:") and f"?revision={staged}" in url

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(url)
            page.wait_for_function(
                "r => document.querySelector('#status').dataset.displayedRevision === r",
                arg=staged,
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.locator("#comment-toggle-btn").is_enabled()
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().enabled") is True

            frame.click("#pause-btn")
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frame.locator("#comment-composer.open").wait_for(timeout=10000)
            frame.fill("#comment-text", "Check wall thickness on staged lid.")
            frame.click("#send-comment-btn")
            frame.locator(".comment-row").first.wait_for(timeout=10000)

            saved = list_comments(isolated_dir)
            assert len(saved) == 1
            assert saved[0]["status"] == "open"
            assert saved[0]["source_revision"] == staged
            assert saved[0]["source_version"] is None
            assert saved[0]["source_receipt_sha256"]

            # Acceptance must be untouched by commenting.
            status = _invoke(runner, "viewer", "status", "--experimental-changes")
            assert status["accepted"]["revision_id"] == accepted

            # Reloading the pinned retained revision preserves the comment and its pin.
            page.reload()
            page.wait_for_function(
                "r => document.querySelector('#status').dataset.displayedRevision === r",
                arg=staged,
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            frame.locator('.comment-pin[data-comment-id="C1"]').wait_for(state="visible", timeout=10000)

            # Viewing the accepted revision must NOT attach the staged revision's pin to accepted.
            accepted_view = _invoke(runner, "view", accepted, "--experimental-changes")
            page.goto(accepted_view["url"])
            page.wait_for_function(
                "r => document.querySelector('#status').dataset.displayedRevision === r",
                arg=accepted,
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            frame.wait_for_timeout(300)
            assert frame.locator('.comment-pin[data-comment-id="C1"]').is_hidden()

            # Agent retrieves the comment via CLI without manually locating files.
            listed = _invoke(runner, "review", "list", "--status", "open")
            assert listed["count"] == 1
            assert listed["comments"][0]["source_revision"] == staged
            assert not errors
        finally:
            browser.close()
            live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_view_loose_step_parts_view_and_offline_snapshot_handoff(
    engine, runner, isolated_dir, monkeypatch
):
    """#290: `view <step>` auto-inits and enables live comments; `parts view` enables comments;
    `file://` snapshot displays a clear offline banner with live-viewer handoff."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    ref_step = isolated_dir / "references" / "holder-hopper-and-scoop.step"
    ref_step.parent.mkdir(parents=True, exist_ok=True)
    export_step(Box(40, 30, 15), str(ref_step))

    viewed = _invoke(runner, "view", str(ref_step))
    assert viewed["project_initialized"] is True
    assert viewed["url"].startswith("http://127.0.0.1:")
    snapshot_url = viewed["snapshot_url"]

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            # 1. Canonical live viewer from `agentcad view references/...step`: Comments works!
            page.goto(viewed["url"])
            frame = _wait_for_active_frame(page)
            assert frame.locator("#comment-toggle-btn").is_enabled()
            frame.click("#pause-btn")
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frame.locator("#comment-composer.open").wait_for(timeout=10000)
            frame.fill("#comment-text", "Add scoop resting notch here.")
            frame.click("#send-comment-btn")
            frame.locator(".comment-row").first.wait_for(timeout=10000)

            listed = _invoke(runner, "review", "list", "--status", "open")
            assert listed["count"] == 1
            assert "scoop resting notch" in listed["comments"][0]["text"]

            # 2. Running `agentcad run` reuses the SAME open live tab (reused=True) and swaps
            #    automatically from the viewed STEP to v1 without leaving the user stuck on the old preview.
            (isolated_dir / "assembly.py").write_text(
                'show_object(Box(30, 20, 6), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
            )
            v1 = _invoke(runner, "run", "assembly.py", "--label", "assy", "--no-preview", "--no-diff", "--no-daemon")
            assert v1["project_viewer"]["reused"] is True
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v1 · assy')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.locator("#comment-toggle-btn").is_enabled()

            # 3. `agentcad parts view` ALSO reuses the same live tab and preserves its isolated part state.
            parts_view = _invoke(runner, "parts", "view", "assy", "--isolate", "lid", "--ghost-rest")
            assert parts_view["url"] == viewed["url"]
            assert parts_view["project_viewer"]["reused"] is True
            assert parts_view["project_viewer"]["opened"] is False
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('assy parts')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.locator("#comment-toggle-btn").is_enabled()
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().enabled") is True
            state = frame.evaluate("window.agentcadViewer.debugState()")
            parts_by_id = {p["id"]: p for p in state["parts"]}
            assert parts_by_id["lid"]["isolated"] is True
            assert state["ghost_rest"] is True

            # Build v2 so latest_build advances beyond v1 and parts_view.
            (isolated_dir / "assembly.py").write_text(
                'show_object(Box(50, 25, 8), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 8) * Box(14, 14, 10), id="lid", name="Lid")\n'
            )
            _invoke(runner, "run", "assembly.py", "--label", "assy-v2", "--no-preview", "--no-diff", "--no-daemon")
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v2 · assy-v2')",
                timeout=60000,
            )

            # 4. Opening the offline `file://` snapshot in a standalone tab shows the offline banner
            #    and its live link preserves the exact view/version context (?view= / ?version=1),
            #    even after v2 has become latest.
            snapshot_page = browser.new_page(viewport={"width": 1400, "height": 900})
            snapshot_errors = []
            snapshot_page.on("pageerror", lambda err: snapshot_errors.append(str(err)))
            snapshot_page.goto(parts_view["snapshot_url"])
            snapshot_page.wait_for_selector("#offline-snapshot-banner.visible", timeout=15000)
            assert snapshot_page.locator("#comment-toggle-btn").is_disabled()
            assert "Offline snapshot" in (snapshot_page.locator("#comment-toggle-btn").get_attribute("title") or "")
            parts_live_href = snapshot_page.locator("#offline-live-link").get_attribute("href")
            assert parts_live_href == parts_view["project_viewer"]["pinned_url"]
            assert "?view=" in parts_live_href
            snapshot_page.goto(parts_live_href)
            snapshot_page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('assy parts')",
                timeout=60000,
            )
            pinned_frame = _wait_for_active_frame(snapshot_page)
            pinned_state = pinned_frame.evaluate("window.agentcadViewer.debugState()")
            assert {p["id"]: p for p in pinned_state["parts"]}["lid"]["isolated"] is True

            # Verify v1 offline snapshot opens pinned ?version=1 (not v2).
            v1_snapshot_page = browser.new_page(viewport={"width": 1400, "height": 900})
            v1_snapshot_page.goto((isolated_dir / v1["viewer"]).as_uri())
            v1_snapshot_page.wait_for_selector("#offline-snapshot-banner.visible", timeout=15000)
            v1_live_href = v1_snapshot_page.locator("#offline-live-link").get_attribute("href")
            assert v1_live_href and v1_live_href.endswith("?version=1")
            v1_snapshot_page.goto(v1_live_href)
            v1_snapshot_page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v1 · assy')",
                timeout=60000,
            )
            v1_snapshot_page.close()
            snapshot_page.close()
            assert not snapshot_errors
            assert not errors
        finally:
            browser.close()
            live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_reused_live_tab_preserves_handoff_mode_and_camera_but_keeps_incremental_state(
    engine, runner, isolated_dir, monkeypatch
):
    """Explicit view_id handoffs (diff --overlay, view --measure, parts view, loose STEP)
    must not have their mode or auto-fit camera clobbered when reusing an open live tab,
    while incremental run vN -> vN+1 still preserves mode and camera."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    import math
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "handoff-mode-smoke", "--no-agent-setup")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(30, 20, 6), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
    )
    v1 = _invoke(runner, "run", "assembly.py", "--label", "assy-v1", "--no-preview", "--no-diff", "--no-daemon")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(34, 22, 6), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 6) * Box(14, 14, 10), id="lid", name="Lid")\n'
    )
    v2 = _invoke(runner, "run", "assembly.py", "--label", "assy-v2", "--no-preview", "--no-daemon")
    huge_step = isolated_dir / "huge_enclosure.step"
    export_step(Box(400, 300, 150), str(huge_step))

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(v2["project_viewer"]["url"])
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v2 · assy-v2')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            frame.click("#btn-single-b")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-b"

            # 1. `diff 1 2 --visual --overlay` on an open single-b tab must open in overlay mode.
            diff_res = _invoke(runner, "diff", "1", "2", "--visual", "--overlay", "--no-daemon")
            assert diff_res["visual"]["project_viewer"]["reused"] is True
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('assy-v1 vs assy-v2')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            assert frame.locator("#overlay-controls").is_visible()
            # Two-model diff Parts tab shows What changed + Current vs. Previous lists.
            frame.click("#btn-parts")
            assert frame.locator("#parts-changes").is_visible()
            assert "What changed" in frame.locator("#parts-changes-heading").text_content()
            assert frame.locator("#parts-previous-col").is_visible()
            assert frame.locator("#parts-previous-list li").count() == 2
            frame.click("#btn-overlay")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"

            # 2. `view <step> --measure` on the open overlay tab must open in spec mode
            #    with #spec-panel visible and NO fallback warning.
            v2_step = isolated_dir / v2["outputs"]["step"]
            measure_res = _invoke(runner, "view", str(v2_step), "--measure")
            assert measure_res["project_viewer"]["reused"] is True
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Viewing assy-v2')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "spec"
            assert frame.locator("#spec-panel").is_visible()
            assert "Previous mode unavailable" not in page.locator("#status").text_content()

            # 3. Switch to non-3D `parts` mode, then run `parts view --isolate lid --ghost-rest`:
            #    must switch back to 3D `single-a` with `lid` isolated (not stuck in `parts`!).
            frame.click("#btn-parts")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "parts"
            parts_res = _invoke(
                runner, "parts", "view", "assy-v2", "--isolate", "lid", "--ghost-rest"
            )
            assert parts_res["project_viewer"]["reused"] is True
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('assy-v2 parts')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            parts_state = frame.evaluate("window.agentcadViewer.debugState()")
            assert parts_state["mode"] == "single-a"
            assert frame.locator("#canvas").is_visible()
            # Single-model view must hide #btn-single-b (no duplicate Current | Current tabs).
            assert not frame.locator("#btn-single-b").is_visible()
            # Disabled Spec check button exposes an instant hover tooltip without a duplicate native title.
            assert frame.locator("#btn-spec").get_attribute("title") is None
            frame.locator("#btn-spec").hover()
            assert frame.locator("#mode-tooltip").is_visible()
            assert frame.locator("#btn-spec").get_attribute("aria-describedby") == "mode-tooltip"
            assert "--measure" in frame.locator("#mode-tooltip").text_content()
            frame.locator("#btn-single-a").hover()
            assert not frame.locator("#mode-tooltip").is_visible()
            assert frame.locator("#btn-spec").get_attribute("aria-describedby") is None
            # Unset part swatches sync to the 3D mesh palette rather than default gray.
            lid_swatch_bg = frame.locator('#part-control-rows [data-part-id="lid"] .swatch').evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            assert lid_swatch_bg != "rgb(192, 192, 192)"
            parts_by_id = {p["id"]: p for p in parts_state["parts"]}
            assert parts_by_id["lid"]["mesh_count"] > 0
            assert parts_by_id["lid"]["isolated"] is True
            assert parts_by_id["lid"]["visible"] is True
            assert parts_by_id["base"]["mesh_count"] > 0
            assert parts_by_id["base"]["ghosted"] is True
            assert parts_state["ghost_rest"] is True

            # Clicking Hide in #part-controls must actually hide lid's 3D meshes even after
            # `view v2/output.step` ran earlier (regression: view must not clobber named output.glb).
            frame.locator('#part-control-rows [data-part-id="lid"] [data-action="hide"]').click()
            after_hide = {p["id"]: p for p in frame.evaluate("window.agentcadViewer.debugState().parts")}
            assert after_hide["lid"]["hidden"] is True
            assert after_hide["lid"]["visible"] is False

            # 4. Viewing a much larger loose STEP file must auto-fit the camera instead of
            #    inheriting the tight camera from the 14mm lid focus.
            cam_small = parts_state["camera"]
            small_dist = math.dist(cam_small["position"], cam_small["target"])
            huge_res = _invoke(runner, "view", str(huge_step))
            assert huge_res["project_viewer"]["reused"] is True
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('huge_enclosure')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            cam_huge = frame.evaluate("window.agentcadViewer.debugState().camera")
            huge_dist = math.dist(cam_huge["position"], cam_huge["target"])
            assert huge_dist > small_dist * 3.0
            assert huge_dist > 300.0

            # 5. Incremental builds (v3 -> v4) STILL preserve mode and camera across swaps.
            (isolated_dir / "assembly.py").write_text(
                'show_object(Box(36, 22, 6), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 6) * Box(14, 14, 10), id="lid", name="Lid")\n'
            )
            _invoke(runner, "run", "assembly.py", "--label", "assy-v3", "--no-preview", "--no-daemon")
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v3 · assy-v3')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            frame.click("#pause-btn")
            frame.click("#btn-overlay")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            cam_v3 = frame.evaluate("window.agentcadViewer.debugState().camera")

            (isolated_dir / "assembly.py").write_text(
                'show_object(Box(38, 22, 6), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 6) * Box(14, 14, 10), id="lid", name="Lid")\n'
            )
            _invoke(runner, "run", "assembly.py", "--label", "assy-v4", "--no-preview", "--no-daemon")
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v4 · assy-v4')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            state_v4 = frame.evaluate("window.agentcadViewer.debugState()")
            assert state_v4["mode"] == "overlay"
            assert math.dist(state_v4["camera"]["position"], cam_v3["position"]) < 1e-2
            assert not errors
        finally:
            browser.close()
            live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_live_tab_steering_via_viewer_configure_and_draft_protection(
    engine, runner, isolated_dir, monkeypatch
):
    """PR 2 (#290): `agentcad viewer configure` steers the open live tab in place
    (mode, camera preset, parts isolate/ghost, comments panel, handoff banner),
    waits while a human has an unsent comment draft, and does not clobber user
    state on subsequent incremental builds."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "steer-live-smoke", "--no-agent-setup")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(30, 20, 6), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
    )
    _invoke(runner, "run", "assembly.py", "--label", "assy-v1", "--no-preview", "--no-diff", "--no-daemon")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(34, 22, 6), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 6) * Box(14, 14, 10), id="lid", name="Lid")\n'
    )
    v2 = _invoke(runner, "run", "assembly.py", "--label", "assy-v2", "--no-preview", "--no-daemon")

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(v2["project_viewer"]["url"])
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Showing v2 · assy-v2')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            # Mark the current iframe DOM node to prove configure updates in place without reloading.
            frame.evaluate("window.__steerMarker = 'same-iframe'")

            # 1. Steer the open tab into overlay + bottom camera + open comments + handoff banner.
            cfg1 = _invoke(
                runner,
                "viewer", "configure",
                "--mode", "overlay",
                "--camera", "bottom",
                "--comments-open",
                "--label", "Underside check",
                "--note", "Inspect hollow lid cavity",
                "--entity-id", "face_v2_001",
            )
            assert cfg1["reused"] is True
            assert cfg1["opened"] is False
            nonce1 = cfg1["viewer_config"]["config_nonce"]

            frame.wait_for_function(
                "n => window.agentcadViewer?.debugState()?.viewer_config?.config_nonce === n",
                arg=nonce1,
                timeout=30000,
            )
            assert frame.evaluate("window.__steerMarker") == "same-iframe"
            state1 = frame.evaluate("window.agentcadViewer.debugState()")
            assert state1["mode"] == "overlay"
            assert state1["comments_open"] is True
            # Bottom camera places camera below target in Three.js Y-up space.
            assert state1["camera"]["position"][1] < state1["camera"]["target"][1]
            assert frame.locator("#agent-handoff-banner.visible").is_visible()
            assert "Underside check" in frame.locator("#agent-handoff-banner-label").text_content()
            assert "Inspect hollow lid cavity" in frame.locator("#agent-handoff-banner-note").text_content()
            assert "face_v2_001" in frame.locator("#agent-handoff-banner-ids").text_content()

            # 2. Protect an unsent comment draft while a new agent configure arrives.
            frame.click("#btn-single-b")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frame.locator("#comment-composer.open").wait_for(timeout=10000)
            frame.fill("#comment-text", "Unsent human draft in progress")

            cfg2 = _invoke(
                runner,
                "viewer", "configure",
                "--mode", "single-a",
                "--camera", "top",
                "--comments-closed",
            )
            nonce2 = cfg2["viewer_config"]["config_nonce"]
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Finish or save your comment')",
                timeout=20000,
            )
            assert frame.locator("#comment-text").input_value() == "Unsent human draft in progress"
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-b"

            # 3. Once the human cancels the draft, the queued config applies automatically!
            frame.click("#cancel-comment-btn")
            frame.wait_for_function(
                "n => window.agentcadViewer?.debugState()?.viewer_config?.config_nonce === n",
                arg=nonce2,
                timeout=30000,
            )
            state2 = frame.evaluate("window.agentcadViewer.debugState()")
            assert state2["mode"] == "single-a"
            assert state2["comments_open"] is False
            assert state2["camera"]["position"][1] > state2["camera"]["target"][1]

            # 4. Steer part isolation + ghosting + handoff banner in place on Current (single-b).
            cfg3 = _invoke(
                runner,
                "viewer", "configure",
                "--mode", "single-b",
                "--isolate", "lid",
                "--focus", "lid",
                "--ghost-rest",
                "--label", "Lid check",
                "--note", "Inspect lid",
            )
            nonce3 = cfg3["viewer_config"]["config_nonce"]
            frame.wait_for_function(
                "n => window.agentcadViewer?.debugState()?.viewer_config?.config_nonce === n",
                arg=nonce3,
                timeout=30000,
            )
            state3 = frame.evaluate("window.agentcadViewer.debugState()")
            assert state3["mode"] == "single-b"
            assert state3["ghost_rest"] is True
            assert {p["id"]: p for p in state3["parts"]}["lid"]["isolated"] is True
            assert frame.locator("#agent-handoff-banner.visible").is_visible()

            # 5. Consecutive `viewer configure` REPLACES prior config instead of accumulating
            #    stale isolated parts, ghost_rest, or handoff banner.
            cfg4 = _invoke(runner, "viewer", "configure", "--camera", "top")
            nonce4 = cfg4["viewer_config"]["config_nonce"]
            frame.wait_for_function(
                "n => window.agentcadViewer?.debugState()?.viewer_config?.config_nonce === n",
                arg=nonce4,
                timeout=30000,
            )
            assert frame.evaluate("window.__steerMarker") == "same-iframe"
            state4 = frame.evaluate("window.agentcadViewer.debugState()")
            assert state4["ghost_rest"] is False
            assert {p["id"]: p for p in state4["parts"]}["lid"]["isolated"] is False
            assert frame.locator("#agent-handoff-banner.visible").count() == 0

            # 6. `--reset-config` clears the active config live in place on the open tab.
            cfg5 = _invoke(
                runner,
                "viewer", "configure",
                "--isolate", "lid",
                "--ghost-rest",
                "--comments-open",
                "--label", "Temporary banner",
            )
            frame.wait_for_function(
                "n => window.agentcadViewer?.debugState()?.viewer_config?.config_nonce === n",
                arg=cfg5["viewer_config"]["config_nonce"],
                timeout=30000,
            )
            assert frame.locator("#agent-handoff-banner.visible").is_visible()
            _invoke(runner, "viewer", "configure", "--reset-config")
            frame.wait_for_function(
                "() => window.agentcadViewer?.debugState()?.viewer_config === null",
                timeout=30000,
            )
            assert frame.evaluate("window.__steerMarker") == "same-iframe"
            state_reset = frame.evaluate("window.agentcadViewer.debugState()")
            assert state_reset["ghost_rest"] is False
            assert {p["id"]: p for p in state_reset["parts"]}["lid"]["isolated"] is False
            assert state_reset["comments_open"] is False
            assert frame.locator("#agent-handoff-banner.visible").count() == 0

            # 7. Explicit CAD camera {position, target} frames an off-origin part at Pos(0, 0, 80)
            #    in Three.js centered Y-up space with updated clip planes.
            off_origin = isolated_dir / "off_origin.step"
            export_step(Pos(0, 0, 80) * Box(20, 20, 20), str(off_origin))
            off_view = _invoke(
                runner,
                "view", str(off_origin),
                "--config-json", json.dumps({"camera": {"position": [0, -35, 80], "target": [0, 0, 80]}}),
            )
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('off_origin')",
                timeout=60000,
            )
            frame = _wait_for_active_frame(page)
            cam = frame.evaluate("window.agentcadViewer.debugState().camera")
            # Target maps to centered model origin (~[0, 0, 0]); camera sits ~35mm in front (+Z in Y-up).
            assert abs(cam["target"][0]) < 1.0 and abs(cam["target"][1]) < 1.0 and abs(cam["target"][2]) < 1.0
            assert abs(cam["position"][0]) < 1.0 and abs(cam["position"][1]) < 1.0 and abs(cam["position"][2] - 35.0) < 1.0
            # Verify the center pixel of the rendered WebGL canvas is model geometry (not #efefef background).
            center_rgb = frame.evaluate("""() => {
                const c = document.getElementById('canvas');
                const tmp = document.createElement('canvas');
                tmp.width = c.width; tmp.height = c.height;
                const ctx = tmp.getContext('2d');
                ctx.drawImage(c, 0, 0);
                const d = ctx.getImageData(Math.floor(c.width / 2), Math.floor(c.height / 2), 1, 1).data;
                return [d[0], d[1], d[2]];
            }""")
            assert center_rgb != [239, 239, 239], f"Camera aimed at background instead of off-origin part: {center_rgb}"
            assert not errors
        finally:
            browser.close()
            live.stop_service()
