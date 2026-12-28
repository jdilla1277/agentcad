"""Phase timings separate what export_step_ms used to hide.

The M71 review found the umbrella export phase lumping source validation,
the STEP write, the reload, and the delivered validation, and the static
script check reported under the name ``validation_ms``. These tests pin the
split and the heartbeat elapsed suffix.
"""

# collect-on-default-profile

from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest

from agentcad import daemon
from agentcad.cli import cli


def _run(runner, isolated_dir, source, label, extra=()):
    assert runner.invoke(cli, ["init", "--runtime", "build123d"]).exit_code == 0
    (isolated_dir / "part.py").write_text(source)
    return runner.invoke(cli, ["run", "part.py", "--label", label, *extra,
                               "--no-preview", "--no-view", "--no-diff", "--no-daemon"])


def test_export_phase_reports_its_parts(runner, isolated_dir):
    result = _run(runner, isolated_dir, "show_object(Box(10, 20, 5))", "split")
    assert result.exit_code == 0, result.output
    timings = json.loads(result.stdout)["timings"]
    for key in ("validation_ms", "script_exec_ms", "metrics_ms", "export_step_ms",
                "source_validation_ms", "export_write_ms", "reload_ms",
                "delivered_validation_ms", "total_ms"):
        assert key in timings, key
    parts = (timings["source_validation_ms"] + timings["export_write_ms"]
             + timings["reload_ms"] + timings["delivered_validation_ms"])
    assert parts <= timings["export_step_ms"] + 5, timings


def test_dry_run_reports_the_same_split(runner, isolated_dir):
    result = _run(runner, isolated_dir, "show_object(Box(10, 20, 5))", "dry", ("--dry-run",))
    assert result.exit_code == 0, result.output
    timings = json.loads(result.stdout)["timings"]
    assert {"source_validation_ms", "export_write_ms", "reload_ms",
            "delivered_validation_ms"} <= set(timings)


def test_contact_check_time_is_visible_within_metrics(runner, isolated_dir):
    result = _run(runner, isolated_dir,
                  'show_object(Box(10,20,5), id="base")\n'
                  'show_object(Pos(20,0,0)*Box(2,2,2), id="spacer")', "contacts")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert 0 <= data["timings"]["contact_checks_ms"] <= data["timings"]["metrics_ms"]


def test_heartbeats_carry_elapsed_seconds(runner, isolated_dir):
    result = _run(runner, isolated_dir, "show_object(Box(10, 20, 5))", "beat")
    assert result.exit_code == 0, result.output
    lines = [l for l in result.stderr.splitlines() if l.startswith("[agentcad] ")]
    assert any("running script" in l for l in lines)
    assert any("writing STEP" in l for l in lines)
    assert any("validating the written STEP" in l for l in lines)
    assert all(l.rstrip().endswith("s)") and "(+" in l for l in lines), lines


@pytest.mark.skipif(not daemon.daemon_supported(), reason="requires a POSIX daemon")
@pytest.mark.parametrize(
    ("runtime", "source"),
    [
        ("build123d", "show_object(Box(10, 20, 5) - Cylinder(2, 5))"),
        pytest.param(
            "cadquery",
            'base = cq.Workplane("XY").box(10, 20, 5)\n'
            'hole = cq.Workplane("XY").cylinder(8, 2)\n'
            'show_object(base.cut(hole))',
            marks=pytest.mark.skipif(find_spec("cadquery") is None, reason="requires CadQuery"),
        ),
    ],
)
def test_run_distinguishes_cold_start_from_a_warm_daemon(tmp_path, runtime, source):
    # The implicit APIs let us exercise the auto-spawn path even when the
    # user's script has no import for the static validator to resolve.
    (tmp_path / "part.py").write_text('print("building part")\n' + source + "\n")
    env = {**os.environ, "PYTHONPATH": str(Path(daemon.__file__).resolve().parents[1])}
    env.pop("AGENTCAD_DAEMON", None)

    def invoke(*args):
        result = subprocess.run(
            [sys.executable, "-m", "agentcad", *args], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    def run(label, *args):
        payload = invoke("run", "part.py", "--label", label, "--no-preview",
                         "--no-diff", "--no-view", *args)
        assert payload["status"] == "success"
        assert payload["runtime"] == runtime
        assert "building part" in payload["script_output"]
        assert payload["timings"]["script_exec_ms"] >= 0
        assert payload["phase_timings"] == payload["timings"]
        return payload

    with tempfile.TemporaryDirectory(prefix="ac66-", dir="/tmp") as directory:
        socket_path = str(Path(directory) / "daemon.sock")
        pid_path = str(Path(directory) / "daemon.pid")
        env.update(AGENTCAD_SOCKET_PATH=socket_path, AGENTCAD_PID_PATH=pid_path)
        invoke("init", "--runtime", runtime)
        try:
            first = run("first")
            assert first.get("via") is None
            assert first["cold_start"] is True

            deadline = time.monotonic() + 10
            while not daemon.daemon_status(socket_path, pid_path).get("running"):
                assert time.monotonic() < deadline, "automatic daemon did not become ready"
                time.sleep(0.05)

            warm = run("warm")
            assert warm["via"] == "daemon"
            assert warm["cold_start"] is False

            standalone = run("standalone", "--no-daemon")
            assert standalone.get("via") is None
            assert standalone["cold_start"] is True

            dry = run("dry", "--no-daemon", "--dry-run")
            assert dry.get("via") is None
            assert dry["cold_start"] is True
        finally:
            daemon.stop_daemon(socket_path, pid_path)


def test_delivered_validation_timings_survive_a_parse_failure(tmp_path):
    from agentcad.core_build import validate_delivered_step
    bad = tmp_path / "bad.step"
    bad.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    timings = {}
    report = validate_delivered_step(bad, timings=timings)
    assert report["is_valid"] is False and report["first_failure"] in ("file_parse", "kernel_load")
    assert "reload_ms" in timings and "delivered_validation_ms" not in timings


def test_invalid_geometry_response_carries_timings(runner, isolated_dir):
    import shutil
    fixtures = Path(__file__).parent / "fixtures" / "validation"
    shutil.copyfile(fixtures / "open_shell.step", isolated_dir / "open_shell.step")
    result = _run(runner, isolated_dir, 'show_object(load_step_shape("open_shell.step"))', "bad")
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert data["status"] == "invalid_geometry"
    assert {"script_exec_ms", "metrics_ms", "export_step_ms", "delivered_validation_ms",
            "total_ms"} <= set(data["timings"])
    assert data["phase_timings"] == data["timings"]
    assert "export_step" in data["completed_phases"]
