"""Browser verification for PR 4 (#332): interactive stencil-capped Section/Cutaway,
ViewerConfig.section live steering, rebuild persistence, and non-overlapping UI."""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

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


def _canvas_orange_cap_pixels(frame) -> int:
    data_url = frame.evaluate("() => document.getElementById('canvas').toDataURL('image/png')")
    raw = base64.b64decode(data_url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as img:
        rgb = img.convert("RGB")
        pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
        count = 0
        for r, g, b in pixels:
            # Three.js ACESFilmic tone-mapped terracotta/amber cap (0xd97706)
            if r > 130 and r - b > 45 and g < r - 10:
                count += 1
        return count


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_interactive_stencil_section_and_live_config(engine, runner, isolated_dir, monkeypatch):
    """#332: Interactive Section/Cutaway renders stencil-capped cross-sections with zero
    WebGL/page errors, separates solid vs hollow caps visually, stays non-overlapping
    with #part-controls/#viewer-tools/#comment-placement-hud, responds to live
    ViewerConfig.section steering, and survives background rebuild swaps."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "section-browser-smoke", "--no-agent-setup")

    # Build a hollow domed lid + base assembly (offset from origin so default midpoint != 0).
    (isolated_dir / "lid.py").write_text(
        'from build123d import Box, Sphere, Pos\n'
        'outer = Sphere(24) - Pos(0, 0, -24) * Box(72, 72, 48)\n'
        'inner = Sphere(20) - Pos(0, 0, -20) * Box(60, 60, 40)\n'
        'hollow_lid = Pos(0, 0, 10) * (outer - inner)\n'
        'show_object(hollow_lid, id="lid", name="Domed Lid")\n'
    )
    v1 = _invoke(runner, "run", "lid.py", "--label", "hollow-lid", "--no-preview", "--no-diff", "--no-daemon")

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(v1["project_viewer"]["url"])
            frame = _wait_for_active_frame(page)
            frame.click("#pause-btn")

            # Initially section is disabled.
            sec0 = frame.evaluate("window.agentcadViewer.debugState().section")
            assert sec0["enabled"] is False
            assert frame.locator("#section-controls").is_hidden()

            # Click Section -> enables cutaway, opens controls, centers on real CAD bounds.
            frame.click("#section-btn")
            frame.locator("#section-controls.open").wait_for(state="visible", timeout=5_000)
            frame.wait_for_timeout(120)
            sec1 = frame.evaluate("window.agentcadViewer.debugState().section")
            assert sec1["enabled"] is True
            assert sec1["axis"] == "x"
            assert abs(sec1["offset_mm"]) < 0.5
            hollow_cap_px = _canvas_orange_cap_pixels(frame)
            assert hollow_cap_px > 40, f"Expected visible stencil cap pixels on hollow lid, got {hollow_cap_px}"

            # Switch axis to Z -> slider centers on real Z bounds [10, 34] => ~22 mm (not 0!).
            frame.click('#section-controls [data-section-axis="z"]')
            frame.wait_for_timeout(100)
            sec_z = frame.evaluate("window.agentcadViewer.debugState().section")
            assert sec_z["axis"] == "z"
            assert 18.0 <= sec_z["offset_mm"] <= 26.0, f"Expected Z midpoint near 22 mm, got {sec_z}"
            assert "Z ≤" in (frame.locator("#section-kept-label").text_content() or "")

            # Flip side -> updates kept label & debug state.
            frame.click("#section-flip-btn")
            frame.wait_for_timeout(80)
            sec_flip = frame.evaluate("window.agentcadViewer.debugState().section")
            assert sec_flip["flip"] is True
            assert "Z ≥" in (frame.locator("#section-kept-label").text_content() or "")

            # Move slider explicitly and verify Reset restores midpoint + unflipped.
            frame.locator("#section-offset").fill("15")
            frame.locator("#section-offset").dispatch_event("input")
            assert frame.evaluate("window.agentcadViewer.debugState().section.offset_mm") == pytest.approx(15.0, abs=0.2)
            frame.click("#section-reset-btn")
            sec_reset = frame.evaluate("window.agentcadViewer.debugState().section")
            assert sec_reset["flip"] is False
            assert 18.0 <= sec_reset["offset_mm"] <= 26.0

            # Layout non-overlap checks across desktop and narrow viewports with Section + Part controls + HUD.
            for width, height in ((1400, 900), (640, 700)):
                page.set_viewport_size({"width": width, "height": height})
                frame.wait_for_timeout(120)
                sec_box = frame.locator("#section-controls").bounding_box()
                tools_box = frame.locator("#viewer-tools").bounding_box()
                parts_box = frame.locator("#part-controls").bounding_box()
                modes_box = frame.locator("#modes").bounding_box()
                assert not _boxes_overlap(sec_box, tools_box), f"section/tools overlap at {width}x{height}"
                assert not _boxes_overlap(sec_box, parts_box), f"section/parts overlap at {width}x{height}"
                assert not _boxes_overlap(sec_box, modes_box), f"section/modes overlap at {width}x{height}"

            page.set_viewport_size({"width": 1400, "height": 900})
            frame.wait_for_timeout(100)

            # Live agent configuration steers the open tab's section, camera, and handoff note in place!
            _invoke(
                runner, "viewer", "configure",
                "--section", "x=0",
                "--camera", "right",
                "--note", "Inspecting hollow dome wall thickness",
                "--no-open",
            )
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.section?.enabled === true && s.section?.axis === 'x' && Math.abs(s.section?.offset_mm) < 0.05); }",
                timeout=15_000,
            )
            frame = _wait_for_active_frame(page)
            assert frame.locator("#agent-handoff-banner").is_visible()
            assert not _boxes_overlap(
                frame.locator("#section-controls").bounding_box(),
                frame.locator("#agent-handoff-banner").bounding_box(),
            )
            hollow_right_cap_px = _canvas_orange_cap_pixels(frame)

            # Surface pinning still works cleanly on unclipped interior surfaces while section is active.
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            frame.click("#cancel-comment-btn")
            frame.click("#close-comments-btn")

            # Rebuild as a solid lookalike -> background swap preserves active section state
            # AND stencil cap covers substantially more pixels than the hollow shell!
            (isolated_dir / "lid.py").write_text(
                'from build123d import Box, Sphere, Pos\n'
                'solid_lid = Pos(0, 0, 10) * (Sphere(24) - Pos(0, 0, -24) * Box(72, 72, 48))\n'
                'show_object(solid_lid, id="lid", name="Domed Lid")\n'
            )
            _invoke(runner, "run", "lid.py", "--label", "solid-lookalike", "--no-preview", "--no-daemon")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.ready === true && s.mode === 'single-b' && s.section?.enabled === true); }",
                timeout=30_000,
            )
            frame = _wait_for_active_frame(page)
            frame.wait_for_timeout(180)
            solid_right_cap_px = _canvas_orange_cap_pixels(frame)
            assert solid_right_cap_px > hollow_right_cap_px * 1.8, (
                f"Expected solid stencil cap ({solid_right_cap_px} px) > 1.8x hollow wall cap ({hollow_right_cap_px} px)"
            )

            # Reset config clears active section cleanly.
            _invoke(runner, "viewer", "configure", "--reset-config", "--no-open")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.section?.enabled === false); }",
                timeout=15_000,
            )
            assert not errors
        finally:
            browser.close()
            live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(240)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_section_review_regressions_cap_pin_config_and_comparison_bounds(engine, runner, isolated_dir, monkeypatch):
    """Regressions for PR #338 review:
    - Omitting `enabled` in ViewerConfig.section enables sectioning; replacement configs
      reset omitted axis/offset/flip and disable manually enabled sectioning.
    - Clicking an opaque stencil cut cap pins the cut plane (point on X=0, normal +X,
      cut part_id) rather than raycasting through to the invisible back wall or rear part.
    - Overlay and Side-by-side slider bounds union Previous (Model A) and Current (Model B)."""
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "section-regressions", "--no-agent-setup")

    # v1 (Previous): wider X in [-27, 10]
    (isolated_dir / "blocks.py").write_text(
        'from build123d import Box, Pos\n'
        'show_object(Pos(-8.5, 0, 10) * Box(37, 16, 20), id="front_block", name="Front Block")\n'
    )
    _invoke(runner, "run", "blocks.py", "--label", "wide-prev", "--no-preview", "--no-diff", "--no-daemon")

    # v2 (Current): narrower X in [-20, 8]: front_block X in [-8, +8] and occluded back_block X in [-20, -10]
    (isolated_dir / "blocks.py").write_text(
        'from build123d import Box, Pos\n'
        'show_object(Pos(0, 0, 10) * Box(16, 16, 20), id="front_block", name="Front Block")\n'
        'show_object(Pos(-15, 0, 10) * Box(10, 16, 20), id="back_block", name="Back Block")\n'
    )
    v2 = _invoke(runner, "run", "blocks.py", "--label", "two-blocks", "--no-preview", "--no-daemon")

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        try:
            page.goto(v2["project_viewer"]["url"])
            frame = _wait_for_active_frame(page)
            frame.click("#pause-btn")

            # 1. Partial JSON section (omitting `enabled`) enables sectioning cleanly.
            _invoke(
                runner, "viewer", "configure",
                "--config-json", '{"mode":"single-b","section":{"axis":"x","offset_mm":0.0},"camera":{"preset":"right"}}',
                "--no-open",
            )
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.section?.enabled === true && s.section?.axis === 'x' && Math.abs(s.section?.offset_mm) < 0.05); }",
                timeout=15_000,
            )
            frame = _wait_for_active_frame(page)
            frame.wait_for_timeout(120)

            # 2. Clicking the opaque X=0 orange cut cap pins X=0 with +X outward normal on front_block
            # (NOT the far back exterior wall X=-8 with -X normal or the occluded back_block).
            frame.click("#comment-toggle-btn")
            frame.click("#new-comment-btn")
            box = frame.locator("#canvas").bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frame.locator("#comment-composer.open").wait_for(timeout=10_000)
            anchor = frame.evaluate("window.agentcadViewer.reviewDebugState().pending_anchor")
            assert abs(anchor["point_mm"][0] - 0.0) < 0.25, f"Expected cut cap X≈0, got {anchor}"
            assert anchor["normal"][0] > 0.9, f"Expected outward +X cap normal, got {anchor}"
            assert anchor["part_id"] == "front_block", f"Expected front_block, got {anchor}"
            frame.click("#cancel-comment-btn")
            frame.click("#close-comments-btn")

            # 3. Consecutive configure calls replace omitted section fields instead of keeping stale ones.
            _invoke(runner, "viewer", "configure", "--mode", "single-b", "--section", "x=5", "--section-flip", "--no-open")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.section?.enabled === true && Math.abs(s.section?.offset_mm - 5) < 0.05 && s.section?.flip === true); }",
                timeout=15_000,
            )
            _invoke(runner, "viewer", "configure", "--mode", "single-b", "--section", "x", "--no-open")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "const s = f?.contentWindow?.agentcadViewer?.debugState(); "
                "return Boolean(s && s.section?.enabled === true && s.section?.flip === false && Math.abs(s.section?.offset_mm - (-6.0)) < 0.2); }",
                timeout=15_000,
            )

            # 4. Manually enabling Section is cleared by a subsequent replacement config omitting `section`.
            _invoke(runner, "viewer", "configure", "--reset-config", "--no-open")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "return f?.contentWindow?.agentcadViewer?.debugState()?.section?.enabled === false; }",
                timeout=15_000,
            )
            frame = _wait_for_active_frame(page)
            frame.click("#section-btn")
            assert frame.evaluate("window.agentcadViewer.debugState().section.enabled") is True
            _invoke(runner, "viewer", "configure", "--camera", "top", "--no-open")
            page.wait_for_function(
                "() => { const f = document.querySelector('#frames iframe:not(.pending)'); "
                "return f?.contentWindow?.agentcadViewer?.debugState()?.section?.enabled === false; }",
                timeout=15_000,
            )

            # 5. Overlay and Side-by-side slider bounds union Previous (X in [-27, 10]) and Current ([-20, 8]).
            frame = _wait_for_active_frame(page)
            for mode_btn in ("#btn-overlay", "#btn-side"):
                frame.click(mode_btn)
                frame.wait_for_timeout(100)
                if not frame.evaluate("window.agentcadViewer.debugState().section.enabled"):
                    frame.click("#section-btn")
                bounds_x = frame.evaluate("window.agentcadViewer.debugState().section.bounds.x")
                assert bounds_x[0] <= -26.9 and bounds_x[1] >= 9.9, f"Expected union X bounds [-27, 10] in {mode_btn}, got {bounds_x}"
                slider_min = float(frame.locator("#section-offset").get_attribute("min"))
                slider_max = float(frame.locator("#section-offset").get_attribute("max"))
                assert slider_min <= -27.0 and slider_max >= 10.0, f"Slider clamped in {mode_btn}: [{slider_min}, {slider_max}]"

            assert not errors
        finally:
            browser.close()
            live.stop_service()
