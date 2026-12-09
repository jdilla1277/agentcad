"""Browser verification for canonical live viewer commenting (#290, #328)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from build123d import Box, export_step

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
