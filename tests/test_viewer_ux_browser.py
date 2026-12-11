"""Browser verification for PR 3 viewer UX fixes (#331, #330, #329)."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest
from build123d import Box, export_step

from agentcad import project_viewer as live
from agentcad.cli import cli


def _invoke(runner, *args, code=0):
    result = runner.invoke(cli, list(args))
    assert result.exit_code == code, (result.stdout, result.exception)
    return json.loads(result.stdout)


def _wait_for_active_frame(page, timeout=60_000):
    page.wait_for_function(
        "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
        "return Boolean(f && f.contentWindow && f.contentWindow.agentcadViewer?.debugState()?.ready === true); }",
        timeout=timeout,
    )
    handle = page.locator("#frames iframe:not(.pending)").element_handle()
    assert handle is not None
    frame = handle.content_frame()
    assert frame is not None
    return frame


def _boxes_overlap(a: dict, b: dict, tol: float = 1.0) -> bool:
    if not a or not b or a["width"] <= 0 or a["height"] <= 0 or b["width"] <= 0 or b["height"] <= 0:
        return False
    return not (
        a["x"] + a["width"] <= b["x"] + tol
        or b["x"] + b["width"] <= a["x"] + tol
        or a["y"] + a["height"] <= b["y"] + tol
        or b["y"] + b["height"] <= a["y"] + tol
    )


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_overlay_surface_pinning_matrix(engine, runner, isolated_dir, monkeypatch):
    """#331: Overlay mode supports surface pinning with Previous/Current target selection,
    visibility rules, exact CAD coordinate binding, preserved comparison state, and Both scope."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "overlay-pin-smoke", "--no-agent-setup")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(40, 30, 8), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 8) * Box(14, 14, 8), id="lid", name="Lid")\n'
    )
    _invoke(runner, "run", "assembly.py", "--label", "v1-base", "--no-preview", "--no-diff", "--no-daemon")
    (isolated_dir / "assembly.py").write_text(
        'show_object(Box(40, 30, 8), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 8) * Box(18, 18, 12), id="lid", name="Lid")\n'
    )
    v2 = _invoke(runner, "run", "assembly.py", "--label", "v2-tall-lid", "--no-preview", "--no-daemon")

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(v2["project_viewer"]["url"])
            frame = _wait_for_active_frame(page)
            frame.click("#pause-btn")

            # Verify exact CAD coordinate match between single-b and overlay Current clicks.
            frame.click("#btn-single-b")
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            page.mouse.click(cx, cy)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            single_b_point = frame.evaluate("window.agentcadViewer.reviewDebugState().pending_anchor.point_mm")
            frame.click("#cancel-comment-btn")

            # Enter Overlay mode and customize opacity sliders.
            frame.click("#btn-overlay")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            frame.locator("#opacity-a").fill("45")
            frame.locator("#opacity-a").dispatch_event("input")
            frame.locator("#opacity-b").fill("85")
            frame.locator("#opacity-b").dispatch_event("input")
            cam_before = frame.evaluate("window.agentcadViewer.debugState().camera")

            # 1. Both visible: default pin target is Current (b); exact point_mm matches single-b.
            frame.click("#new-comment-btn")
            frame.locator("#overlay-pin-target").wait_for(state="visible", timeout=5_000)
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().overlay_pin_target") == "b"
            assert frame.locator("#overlay-target-a").text_content() == "Previous"
            assert frame.locator("#overlay-target-b").text_content() == "Current"
            page.mouse.click(cx, cy)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            overlay_b_point = frame.evaluate("window.agentcadViewer.reviewDebugState().pending_anchor.point_mm")
            assert math.dist(single_b_point, overlay_b_point) < 0.05

            frame.fill("#comment-text", "Overlay current pin")
            frame.click("#send-comment-btn")
            frame.wait_for_function("() => window.agentcadViewer.reviewDebugState().comments.length === 1", timeout=10_000)
            # Comparison context preserved after save.
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            assert frame.locator("#opacity-a").input_value() == "45"
            assert frame.locator("#opacity-b").input_value() == "85"
            assert math.dist(frame.evaluate("window.agentcadViewer.debugState().camera").get("position"), cam_before["position"]) < 1e-2
            c1 = frame.evaluate("window.agentcadViewer.reviewDebugState().comments[0]")
            assert c1["source_version"] == 2
            assert c1["target"]["source_model"] == "b"
            assert c1["view"]["mode"] == "overlay"

            # 2. Switch target to Previous (a) before placing.
            frame.click("#new-comment-btn")
            frame.click("#overlay-target-a")
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().overlay_pin_target") == "a"
            page.mouse.click(cx, cy)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            frame.fill("#comment-text", "Overlay previous pin")
            frame.click("#send-comment-btn")
            frame.wait_for_function("() => window.agentcadViewer.reviewDebugState().comments.length === 2", timeout=10_000)
            c2 = frame.evaluate("window.agentcadViewer.reviewDebugState().comments[1]")
            assert c2["source_version"] == 1
            assert c2["target"]["source_model"] == "a"

            # 3. Only Previous visible: auto-targets Previous and disables Current target button.
            frame.uncheck("#visible-b")
            frame.click("#new-comment-btn")
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().overlay_pin_target") == "a"
            assert frame.locator("#overlay-target-b").is_disabled()
            page.keyboard.press("Escape")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            assert not frame.locator("#visible-b").is_checked()

            # 4. Both hidden: actionable status, does not open composer or mention A/B jargon.
            frame.uncheck("#visible-a")
            frame.click("#new-comment-btn")
            assert frame.evaluate("window.agentcadViewer.reviewDebugState().overlay_pin_target") is None
            page.mouse.click(cx, cy)
            assert frame.locator("#comment-composer.open").count() == 0
            status_text = frame.locator("#comment-status").text_content() or ""
            assert "Show Previous or Current in Overlay controls" in status_text
            assert "A or B" not in status_text
            page.keyboard.press("Escape")

            # 5. Re-enable both, place a pin with Both scope, then verify clicking C1 restores overlay.
            frame.check("#visible-a")
            frame.check("#visible-b")
            frame.click("#new-comment-btn")
            page.mouse.click(cx, cy)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            frame.click('[data-comment-scope="both"]')
            frame.fill("#comment-text", "Compare lid height increase")
            frame.click("#send-comment-btn")
            frame.wait_for_function("() => window.agentcadViewer.reviewDebugState().comments.length === 3", timeout=10_000)
            c3 = frame.evaluate("window.agentcadViewer.reviewDebugState().comments[2]")
            assert c3["target"]["scope"] == "both"
            assert c3["target"]["model"] == "both"
            assert c3["target"]["source_model"] in {"a", "b"}
            assert c3["source_version"] in {1, 2}

            # Switching away and clicking saved Overlay comment C1 restores Overlay mode.
            frame.click("#btn-single-a")
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-a"
            frame.locator('.comment-row[data-comment-id="C1"]').click()
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "overlay"
            assert not errors
        finally:
            browser.close()
            live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_topbar_non_overlap_and_spec_panel_dismissal(engine, runner, isolated_dir, monkeypatch):
    """#330 + #329: Coordinated wrapping topbar never overlaps long retained revision labels,
    floating panels, or placement HUD across desktop and narrow viewports; #spec-panel closes
    cleanly via Close button, active toolbar toggle, and Escape while preserving camera & receipt."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "ux-layout-smoke", "--no-agent-setup")
    (isolated_dir / "part.py").write_text(
        'show_object(Box(30, 20, 8), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 8) * Box(12, 12, 8), id="lid", name="Lid")\n'
    )
    acc = _invoke(
        runner, "run", "part.py", "--label", "accepted-base",
        "--no-preview", "--no-diff", "--no-daemon", "--experimental-changes",
    )
    accepted_rev = acc["change"]["revision_id"]
    (isolated_dir / "part.py").write_text(
        'show_object(Box(34, 22, 8), id="base", name="Base")\n'
        'show_object(Pos(0, 0, 8) * Box(14, 14, 10), id="lid", name="Lid")\n'
    )
    staged = _invoke(
        runner, "run", "part.py", "--label", "staged-candidate", "--stage",
        "--no-preview", "--no-diff", "--no-daemon", "--experimental-changes",
    )
    staged_rev = staged["change"]["revision_id"]
    viewed = _invoke(runner, "view", staged_rev, "--experimental-changes", "--no-open")

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(viewed["url"])
            frame = _wait_for_active_frame(page)
            frame.locator("#spec-panel").wait_for(state="visible", timeout=15_000)

            # #329: Accessible Close button, aria-expanded/pressed, immutable receipt, camera preserved.
            close_btn = frame.get_by_role("button", name="Close Change checks")
            assert close_btn.is_visible()
            assert frame.locator("#btn-spec").get_attribute("aria-expanded") == "true"
            assert frame.locator("#btn-spec").get_attribute("aria-pressed") == "true"

            frame.click("#pause-btn")
            cam_open = frame.evaluate("window.agentcadViewer.debugState().camera")
            receipt_text = frame.locator("#spec-panel .scroll").inner_text()

            # #330: Check topbar non-overlap across desktop and narrow viewports with drawers open/closed.
            assert frame.locator("#label-left").get_attribute("data-full-label") == f"Retained · {staged_rev}"
            assert frame.locator("#label-left").get_attribute("title") == f"Retained · {staged_rev}"
            assert frame.locator("#label-left-copy").is_visible()

            for width, height in ((1400, 900), (1370, 900), (900, 700), (640, 700)):
                page.set_viewport_size({"width": width, "height": height})
                frame.wait_for_timeout(120)
                label_box = frame.locator("#label-left").bounding_box()
                modes_box = frame.locator("#modes").bounding_box()
                assert not _boxes_overlap(label_box, modes_box), f"Overlap at {width}x{height}: {label_box} vs {modes_box}"
                assert modes_box["x"] >= 0 and modes_box["x"] + modes_box["width"] <= width + 1

            page.set_viewport_size({"width": 1400, "height": 900})
            frame.wait_for_timeout(100)

            # Close via Close button -> unobstructed single-a 3D view with preserved camera.
            close_btn.click()
            assert frame.locator("#spec-panel").is_hidden()
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-a"
            assert frame.locator("#btn-spec").get_attribute("aria-expanded") == "false"
            cam_closed = frame.evaluate("window.agentcadViewer.debugState().camera")
            assert math.dist(cam_open["position"], cam_closed["position"]) < 1e-3

            # Reopen via #btn-spec -> exact same receipt, accepted revision unchanged.
            frame.click("#btn-spec")
            assert frame.locator("#spec-panel").is_visible()
            assert frame.locator("#spec-panel .scroll").inner_text() == receipt_text

            # Close via active #btn-spec toggle.
            frame.click("#btn-spec")
            assert frame.locator("#spec-panel").is_hidden()

            # Reopen, test Escape priority with comment placement, then Escape closes #spec-panel.
            frame.click("#btn-spec")
            assert frame.locator("#spec-panel").is_visible()
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            assert frame.locator("#comment-placement-hud").is_visible()
            # Ensure HUD doesn't overlap #viewer-topbar even with both drawers open.
            assert not _boxes_overlap(
                frame.locator("#viewer-topbar").bounding_box(),
                frame.locator("#comment-placement-hud").bounding_box(),
            )
            # First Escape cancels placement only; #spec-panel stays open.
            page.keyboard.press("Escape")
            assert frame.locator("#comment-placement-hud").is_hidden()
            assert frame.locator("#spec-panel").is_visible()
            # Second Escape closes #spec-panel.
            page.keyboard.press("Escape")
            assert frame.locator("#spec-panel").is_hidden()

            # Verify acceptance was never mutated by opening/closing checks.
            status = _invoke(runner, "viewer", "status", "--experimental-changes")
            assert status["accepted"]["revision_id"] == accepted_rev

            # Also verify non-overlap in Overlay + Side-by-side + Part-controls on a 2-version viewer.
            std_dir = isolated_dir.parent / f"{isolated_dir.name}_std"
            std_dir.mkdir(exist_ok=True)
            monkeypatch.chdir(std_dir)
            _invoke(runner, "init", "--name", "std-layout-smoke", "--no-agent-setup")
            (std_dir / "two.py").write_text(
                'show_object(Box(30, 20, 6), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 6) * Box(12, 12, 8), id="lid", name="Lid")\n'
            )
            _invoke(runner, "run", "two.py", "--label", "very-long-previous-version-label-001", "--no-preview", "--no-diff", "--no-daemon")
            (std_dir / "two.py").write_text(
                'show_object(Box(34, 22, 6), id="base", name="Base")\n'
                'show_object(Pos(0, 0, 6) * Box(15, 15, 10), id="lid", name="Lid")\n'
            )
            v2 = _invoke(runner, "run", "two.py", "--label", "very-long-current-version-label-002", "--no-preview", "--no-daemon")
            page.goto(v2["project_viewer"]["url"])
            frame = _wait_for_active_frame(page)

            for width, height in ((1400, 900), (900, 700), (640, 700)):
                page.set_viewport_size({"width": width, "height": height})
                frame.click("#btn-side")
                frame.wait_for_timeout(100)
                modes_box = frame.locator("#modes").bounding_box()
                left_box = frame.locator("#label-left").bounding_box()
                right_box = frame.locator("#label-right").bounding_box()
                assert not _boxes_overlap(modes_box, left_box), f"side modes/left overlap at {width}x{height}"
                assert not _boxes_overlap(modes_box, right_box), f"side modes/right overlap at {width}x{height}"
                assert not _boxes_overlap(left_box, right_box), f"side left/right overlap at {width}x{height}"

                frame.click("#btn-overlay")
                frame.click("#comment-toggle-btn") if not frame.evaluate("window.agentcadViewer.debugState().comments_open") else None
                frame.click("#new-comment-btn")
                frame.wait_for_timeout(100)
                modes_box = frame.locator("#modes").bounding_box()
                ov_box = frame.locator("#overlay-controls").bounding_box()
                hud_box = frame.locator("#comment-placement-hud").bounding_box()
                assert not _boxes_overlap(modes_box, ov_box), f"overlay modes/controls overlap at {width}x{height}"
                assert not _boxes_overlap(modes_box, hud_box), f"overlay modes/hud overlap at {width}x{height}"
                assert not _boxes_overlap(ov_box, hud_box), f"overlay controls/hud overlap at {width}x{height}"
                page.keyboard.press("Escape")

                frame.click("#btn-single-b")
                frame.wait_for_timeout(100)
                modes_box = frame.locator("#modes").bounding_box()
                label_box = frame.locator("#label-left").bounding_box()
                parts_box = frame.locator("#part-controls").bounding_box()
                assert not _boxes_overlap(modes_box, label_box), f"single modes/label overlap at {width}x{height}"
                assert not _boxes_overlap(modes_box, parts_box), f"single modes/parts overlap at {width}x{height}"
                assert not _boxes_overlap(label_box, parts_box), f"single label/parts overlap at {width}x{height}"

            assert not errors
        finally:
            browser.close()
            live.stop_service()
