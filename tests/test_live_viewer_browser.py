"""The actual conversational loop: real CAD builds and a persistent browser."""
import json
import os
import shlex
import shutil
import time

import pytest

from agentcad.cli import cli
from agentcad import project_viewer as live


SCRIPT = '''
plate = Box(60, 40, 5) - Cylinder(radius=3, height=10)
rib = Box(4, 30, 12).translate((15, 0, 6))
show_object(plate, id="plate", options={"color":"steelblue"})
show_object(rib, id="rib", options={"color":"coral"})
'''


@pytest.mark.browser
@pytest.mark.timeout(300)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_live_loop_twenty_builds_failure_import_and_restart(engine, runner, isolated_dir, monkeypatch):
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    assert runner.invoke(cli, ["init", "--name", "live-loop"]).exit_code == 0
    script = isolated_dir / "model.py"
    script.write_text(SCRIPT)

    def build(number, extra=()):
        result = runner.invoke(cli, ["run", str(script), "--label", f"edit{number}",
                                    "--no-preview", "--no-diff", "--no-daemon", *extra])
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    first = build(1)
    assert "project_viewer" in first, first
    url = first["project_viewer"]["url"]
    errors = []
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(headless=True)
        page = browser.new_page(viewport={"width":1280, "height":800})
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(url)

            def showing(number):
                page.wait_for_function("n => document.querySelector('#status').textContent.includes('Showing v' + n + ' ·')", arg=number, timeout=45000)
                frame = page.locator("iframe:not(.pending)").element_handle().content_frame()
                assert frame.evaluate("window.agentcadViewer.debugState().ready")
                return frame

            frame = showing(1)
            frame.click("#pause-btn")
            frame.click("#btn-parts")
            initial = frame.evaluate("window.agentcadViewer.captureState()")
            for number in range(2, 21):
                script.write_text(SCRIPT.replace("radius=3", f"radius={3 + number / 10}"))
                result = build(number)
                assert result["project_viewer"]["url"] == url
                assert result["project_viewer"]["reused"]
                frame = showing(number)
                state = frame.evaluate("window.agentcadViewer.captureState()")
                assert state["mode"] == "parts"
                assert state["autoRotate"] is False
                assert state["position"] == pytest.approx(initial["position"])
                assert state["target"] == pytest.approx(initial["target"])
                assert len(page.context.pages) == 1
            assert opened == [url]

            script.write_text("this is invalid python !")
            failed = runner.invoke(cli, ["run", str(script), "--label", "broken", "--no-daemon"])
            assert failed.exit_code != 0
            page.wait_for_function("document.querySelector('#status').textContent.includes('Latest build failed')")
            assert "Showing v20" in page.locator("#status").inner_text()
            assert frame.evaluate("window.agentcadViewer.debugState().ready")

            # A dry-run failure does not overwrite the live attempt record.
            previous = live.read_json(live.project_record(live.project_token(isolated_dir)))["attempt"]
            runner.invoke(cli, ["run", str(script), "--label", "dry", "--dry-run", "--no-daemon"])
            assert live.read_json(live.project_record(live.project_token(isolated_dir)))["attempt"] == previous

            # Import has no parts panel: the unsupported mode falls back visibly.
            imported = runner.invoke(cli, ["import", str(isolated_dir / "v20_edit20/output.step"),
                                          "--label", "imported", "--no-diff", "--no-daemon"])
            assert imported.exit_code == 0, imported.output
            delivered = json.loads(imported.stdout)
            # Default Inspect delivery coexists with the live viewer. The
            # bounded reply can omit viewer detail; its snapshot retains it.
            assert delivered["inspection_job"]["status"] == "complete"
            assert delivered["inspection"]["recognition"]["status"] == "not_available"
            recovery = runner.invoke(cli, [*shlex.split(delivered["response_snapshot"]["retrieve"])[1:], "--no-daemon"])
            assert recovery.exit_code == 0, recovery.output
            complete = json.loads(recovery.stdout)
            assert complete["project_viewer"]["url"] == url
            frame = showing(21)
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-a"
            assert "Previous mode unavailable" in page.locator("#status").inner_text()
            # Actual rendered geometry, not only a ready flag.
            assert frame.locator("#canvas").evaluate("c => c.width > 0 && c.height > 0")

            # Service disconnect degrades cleanly to Offline · Static view with
            # an offline-safe snapshot link, then reconnects automatically.
            live.stop_service()
            page.wait_for_function("document.querySelector('#status').textContent.includes('Offline · Static view')")
            assert page.locator("#status").get_attribute("data-connection-state") == "offline"
            assert page.locator("#snapshot").inner_text() == "Save snapshot (.html)"
            assert (page.locator("#snapshot").get_attribute("href") or "").startswith("blob:")
            live.ensure_service()
            page.wait_for_function("document.querySelector('#status').dataset.connectionState === 'live'")
            assert page.locator("#snapshot").inner_text() == "Static snapshot ↗"
            assert page.url == url
            assert live.open_project(isolated_dir, lambda _: pytest.fail('duplicate after restart'))["reused"]

            # --no-view updates connected pages if it still generates a viewer.
            script.write_text(SCRIPT)
            build(22, ["--no-view", "--preview"])
            frame = showing(22)
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-a"
            # When A becomes the prior model, a current-only selection follows B.
            build(23, ["--diff"])
            frame = showing(23)
            assert frame.evaluate("window.agentcadViewer.debugState().mode") == "single-b"
            frame.click("#btn-overlay")
            overlay = frame.evaluate("window.agentcadViewer.captureState()")
            build(24, ["--diff"])
            frame = showing(24)
            after = frame.evaluate("window.agentcadViewer.captureState()")
            assert after["mode"] == "overlay"
            assert after["position"] == pytest.approx(overlay["position"])
            assert opened == [url]
            assert not errors, errors
        finally:
            browser.close()


@pytest.mark.browser
@pytest.mark.timeout(180)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_live_viewer_offline_grace_archived_stop_and_offline_snapshot(engine, runner, isolated_dir, monkeypatch):
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda _url: True)
    project_dir = isolated_dir / "proj"
    project_dir.mkdir()
    monkeypatch.chdir(project_dir)

    assert runner.invoke(cli, ["init", "--name", "offline-resilience", "--no-agent-setup"]).exit_code == 0
    script = project_dir / "part.py"
    script.write_text(SCRIPT)
    first = runner.invoke(cli, ["run", str(script), "--label", "v1-check", "--no-preview", "--no-diff", "--no-daemon"])
    assert first.exit_code == 0, first.output
    url = json.loads(first.stdout)["project_viewer"]["url"]

    errors = []
    try:
        with sync_playwright() as playwright:
            browser = getattr(playwright, engine).launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(url)
                page.wait_for_function(
                    "() => document.querySelector('#status').textContent.includes('Showing v1 ·')",
                    timeout=45000,
                )

                # 1. Two transient /state failures must stay silently in 'live' (grace period).
                transient_remaining = {"count": 2}
                observed_states = []

                def intercept_transient(route):
                    if transient_remaining["count"] > 0:
                        transient_remaining["count"] -= 1
                        route.abort("failed")
                    else:
                        route.continue_()

                page.route("**/state?*", intercept_transient)
                deadline = time.monotonic() + 10
                while transient_remaining["count"] > 0 and time.monotonic() < deadline:
                    observed_states.append(page.locator("#status").get_attribute("data-connection-state"))
                    page.wait_for_timeout(150)
                page.wait_for_timeout(1200)
                observed_states.append(page.locator("#status").get_attribute("data-connection-state"))
                page.unroute("**/state?*", intercept_transient)
                assert all(s == "live" for s in observed_states), observed_states

                # 2. Stopping the service transitions calmly to Offline · Static view with
                #    a working in-memory Blob snapshot download, pauses iframe comment polling,
                #    clears any offline #comment-status error on reconnect, and restores the live link.
                frame = page.locator("iframe:not(.pending)").element_handle().content_frame()
                frame.locator("#comment-toggle-btn").click()
                # Force a real loadReviewComments() failure while going offline so #comment-status
                # holds the offline error message, then verify reconnecting clears it even with
                # unchanged comments.
                fail_comments = {"remaining": 1}

                def intercept_comment_fail(route):
                    if fail_comments["remaining"] > 0:
                        fail_comments["remaining"] -= 1
                        route.abort("failed")
                    else:
                        route.continue_()

                page.route("**/review/comments", intercept_comment_fail)
                page.wait_for_function(
                    "() => { const f = document.querySelector('iframe:not(.pending)'); return f && f.contentDocument && f.contentDocument.querySelector('#comment-status').textContent.includes('Cannot reach local review service'); }",
                    timeout=10000,
                )
                page.unroute("**/review/comments", intercept_comment_fail)

                live.stop_service()
                page.wait_for_function(
                    "() => document.querySelector('#status').dataset.connectionState === 'offline'",
                    timeout=15000,
                )
                assert "Offline · Static view" in page.locator("#status").inner_text()
                assert not page.locator("#status").evaluate("el => el.classList.contains('warning')")
                assert page.locator("#snapshot").inner_text() == "Save snapshot (.html)"
                blob_href = page.locator("#snapshot").get_attribute("href") or ""
                assert blob_href.startswith("blob:")
                assert page.locator("#snapshot").get_attribute("download") == "agentcad-v1-check.html"
                blob_html = page.evaluate("async url => await (await fetch(url)).text()", blob_href)
                assert "<!DOCTYPE html>" in blob_html and "agentcadViewer" in blob_html

                live.ensure_service()
                page.wait_for_function(
                    "() => document.querySelector('#status').dataset.connectionState === 'live'",
                    timeout=20000,
                )
                assert page.locator("#snapshot").inner_text() == "Static snapshot ↗"
                page.wait_for_function(
                    "() => { const f = document.querySelector('iframe:not(.pending)'); return f && f.contentDocument && f.contentDocument.querySelector('#comment-status').textContent === ''; }",
                    timeout=10000,
                )

                # 3. Missing pinned version (?version=99) on a live project must NOT misclassify
                #    as Archived · Static view, must keep #latest-build clickable, and must not
                #    claim a loaded 3D view exists.
                missing_page = browser.new_page(viewport={"width": 1280, "height": 800})
                try:
                    missing_page.goto(url + "?version=99")
                    missing_page.wait_for_function(
                        "() => document.querySelector('#status').textContent.includes('Version v99 was not found')",
                        timeout=15000,
                    )
                    assert missing_page.locator("#status").get_attribute("data-connection-state") == "live"
                    assert "Archived" not in missing_page.locator("#status").inner_text()
                    assert missing_page.locator("#latest-build").is_visible()
                    assert not missing_page.locator("#snapshot").is_visible()
                finally:
                    missing_page.close()

                # 4. Deleting the project directory (403 Project path changed) transitions to
                #    Archived · Static view, evicts the 90s client lease so a recreated project
                #    opens a fresh tab (reused=False), keeps Save snapshot (.html) working,
                #    and stops BOTH /state AND iframe /review/comments polling.
                shutil.rmtree(project_dir)
                page.wait_for_function(
                    "() => document.querySelector('#status').dataset.connectionState === 'archived'",
                    timeout=15000,
                )
                assert "Archived · Static view" in page.locator("#status").inner_text()
                assert "reconnecting" not in page.locator("#status").inner_text().lower()
                assert not page.locator("#status").evaluate("el => el.classList.contains('warning')")
                assert page.locator("#snapshot").inner_text() == "Save snapshot (.html)"
                archived_blob = page.locator("#snapshot").get_attribute("href") or ""
                assert archived_blob.startswith("blob:")

                requests_after_archive = []
                page.on(
                    "request",
                    lambda req: requests_after_archive.append(req.url)
                    if ("/state?" in req.url or "/review/comments" in req.url)
                    else None,
                )
                page.wait_for_timeout(4000)
                assert requests_after_archive == [], requests_after_archive

                # Recreate the project within 90s: lease eviction means open_project must NOT
                # treat the archived tab as an active reusable client.
                project_dir.mkdir()
                monkeypatch.chdir(project_dir)
                assert runner.invoke(cli, ["init", "--name", "offline-resilience", "--no-agent-setup"]).exit_code == 0
                rebuilt = runner.invoke(
                    cli, ["run", str(script.write_text(SCRIPT) and script), "--label", "v1-rebuilt", "--no-preview", "--no-diff", "--no-daemon"]
                )
                assert rebuilt.exit_code == 0, rebuilt.output
                rebuilt_data = json.loads(rebuilt.stdout)
                assert rebuilt_data["project_viewer"]["reused"] is False
                assert not errors, errors
            finally:
                browser.close()
    finally:
        live.stop_service()


@pytest.mark.browser
@pytest.mark.timeout(180)
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_live_viewer_version_switcher_navigation_and_offline_guard(engine, runner, isolated_dir, monkeypatch):
    if os.environ.get("AGENTCAD_BROWSER_SMOKE") != "1":
        pytest.skip("set AGENTCAD_BROWSER_SMOKE=1")
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    monkeypatch.setattr("webbrowser.open", lambda _url: True)
    project_dir = isolated_dir / "proj"
    project_dir.mkdir()
    monkeypatch.chdir(project_dir)

    assert runner.invoke(cli, ["init", "--name", "version-switcher", "--no-agent-setup"]).exit_code == 0
    script = project_dir / "part.py"
    script.write_text(SCRIPT)
    v1 = runner.invoke(cli, ["run", str(script), "--label", "v1-hollow", "--no-preview", "--no-diff", "--no-daemon"])
    assert v1.exit_code == 0, v1.output
    url = json.loads(v1.stdout)["project_viewer"]["url"]

    errors = []
    try:
        with sync_playwright() as playwright:
            browser = getattr(playwright, engine).launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(url)
                page.wait_for_function(
                    "() => document.querySelector('#status').textContent.includes('Showing v1 · v1-hollow')",
                    timeout=45000,
                )
                switcher = page.locator("#version-switcher")
                # Hidden when only one recorded version exists.
                assert not switcher.is_visible()
                assert page.locator("#snapshot").inner_text() == "Static snapshot ↗"
                assert "standalone static HTML snapshot" in (page.locator("#snapshot").get_attribute("title") or "")

                # Build v2: switcher appears with Latest + newest-first version list.
                script.write_text(SCRIPT.replace("radius=3", "radius=5"))
                v2 = runner.invoke(cli, ["run", str(script), "--label", "v2-seated-knob", "--no-preview", "--no-diff", "--no-daemon"])
                assert v2.exit_code == 0, v2.output
                page.wait_for_function(
                    "() => document.querySelector('#status').textContent.includes('Showing v2 · v2-seated-knob')",
                    timeout=45000,
                )
                assert switcher.is_visible()
                assert switcher.is_enabled()
                assert switcher.input_value() == "latest"
                option_texts = switcher.locator("option").all_inner_texts()
                assert option_texts == [
                    "Latest (v2 · v2-seated-knob)",
                    "v2 · v2-seated-knob",
                    "v1 · v1-hollow",
                ]

                # Switch from Latest -> v1 (?version=1) inside the live viewer shell.
                switcher.select_option("1")
                page.wait_for_function(
                    "() => location.search === '?version=1' && document.querySelector('#status').textContent.includes('Showing v1 · v1-hollow')",
                    timeout=45000,
                )
                assert "Pinned version" in page.locator("#status").inner_text()
                assert switcher.is_visible()
                assert switcher.is_enabled()
                assert switcher.input_value() == "1"
                assert page.locator("#latest-build").is_visible()
                frame = page.locator("iframe:not(.pending)").element_handle().content_frame()
                assert frame.evaluate("window.agentcadViewer.debugState().ready")

                # Offline static mode disables version navigation and preserves Save snapshot (.html).
                live.stop_service()
                page.wait_for_function(
                    "() => document.querySelector('#status').dataset.connectionState === 'offline'",
                    timeout=15000,
                )
                assert switcher.is_disabled()
                assert "offline" in (switcher.get_attribute("title") or "").lower()
                assert page.locator("#snapshot").inner_text() == "Save snapshot (.html)"

                # Reconnecting re-enables version switching and restores Static snapshot link.
                live.ensure_service()
                page.wait_for_function(
                    "() => document.querySelector('#status').dataset.connectionState === 'live'",
                    timeout=20000,
                )
                assert switcher.is_enabled()
                assert page.locator("#snapshot").inner_text() == "Static snapshot ↗"

                # Switch back from v1 -> Latest (unpinned live URL).
                switcher.select_option("latest")
                page.wait_for_function(
                    "() => location.search === '' && document.querySelector('#status').textContent.includes('Showing v2 · v2-seated-knob')",
                    timeout=45000,
                )
                assert page.url == url
                assert switcher.input_value() == "latest"
                assert not page.locator("#latest-build").is_visible()

                # Active ad-hoc view (diff --visual) shows View: ... and still lets user jump to v1.
                diff_res = runner.invoke(cli, ["diff", "1", "2", "--visual", "--no-daemon"])
                assert diff_res.exit_code == 0, diff_res.output
                page.wait_for_function(
                    "() => document.querySelector('#version-switcher').value === 'active-view'",
                    timeout=45000,
                )
                assert switcher.locator("option").first.inner_text().startswith("View: ")
                switcher.select_option("1")
                page.wait_for_function(
                    "() => location.search === '?version=1' && document.querySelector('#status').textContent.includes('Showing v1 · v1-hollow')",
                    timeout=45000,
                )
                assert not errors, errors
            finally:
                browser.close()
    finally:
        live.stop_service()
