"""Exercise a copy of the recipe using the local CLI and actual exports."""

import json
from math import dist
from pathlib import Path
import shutil

from click.testing import CliRunner
import pytest

from agentcad.cli import cli

RECIPE = Path(__file__).resolve().parents[1]


def test_placement_and_pitch_targets_agree():
    step = json.loads((RECIPE / "checks.json").read_text())
    stl = json.loads((RECIPE / "drawing.json").read_text())
    bores = next(f for f in step["features"] if f["type"] == "positioned_cylinders")
    holes = stl["expected_holes"]
    assert bores["positions_mm"] == [h["center"] for h in holes]
    for hole in holes:
        assert bores["diameter_mm"] == hole["diameter"]
        assert bores["diameter_tolerance_mm"] == hole["tolerance"]
        assert bores["position_tolerance_mm"] == hole["tolerance"]
    assert stl["expected_hole_spacing"]["distance"] == dist(*bores["positions_mm"])


@pytest.mark.parametrize(
    "centers,clip,expected_failures",
    [
        ((-20, 20), 8, set()),
        ((-20.04, 20.04), 8, set()),  # Individual positions pass even with 40.08 pitch.
        ((-20, 20.5), 8, {"locating_bores"}),
        ((-20, 20), 1, {"clipped_corner"}),
    ],
)
def test_copied_plate_exports_and_checks(
    tmp_path, monkeypatch, centers, clip, expected_failures
):
    copied = tmp_path / "my plate"
    shutil.copytree(
        RECIPE, copied, ignore=shutil.ignore_patterns("build", "__pycache__")
    )
    monkeypatch.chdir(copied)
    example = copied / "example.py"
    script = example.read_text()
    if centers != (-20, 20):
        assert "left_x, right_x = -20, 20" in script
        example.write_text(
            script.replace("left_x, right_x = -20, 20", f"left_x, right_x = {centers}")
        )
    elif clip != 8:
        assert "clip = 8" in script
        example.write_text(script.replace("clip = 8", f"clip = {clip}"))

    runner = CliRunner()
    init = runner.invoke(cli, ["init", "--runtime", "build123d", "--no-agent-setup"])
    assert init.exit_code == 0, init.output
    run = runner.invoke(
        cli,
        [
            "run",
            "example.py",
            "--label",
            "plate",
            "--export",
            "stl",
            "--no-preview",
            "--no-view",
            "--no-daemon",
        ],
    )
    assert run.exit_code == 0, run.output
    outputs = json.loads(run.stdout)["outputs"]
    for kind in ("step", "stl"):
        artifact = Path(outputs[kind])
        assert artifact.is_relative_to(copied / "build")
        assert artifact.stat().st_size > 0
    check = runner.invoke(
        cli, ["check-spec", outputs["step"], "checks.json", "--no-daemon"]
    )
    assert check.exit_code == 0, check.output
    result = json.loads(check.stdout)
    assert result["passed"] == (not expected_failures)
    failures = {f["name"] for f in result["matched_features"] if not f["passed"]}
    assert failures == expected_failures

    # Confirm the sub-tolerance edit reached the STEP. A pass on an unchanged
    # pair of centers would give the same status for the wrong reason.
    if "locating_bores" not in failures:
        bores = next(
            f for f in result["matched_features"] if f["name"] == "locating_bores"
        )
        measured = sorted(m["measured_mm"][0] for m in bores["measured"]["matches"])
        assert measured == pytest.approx(centers)
