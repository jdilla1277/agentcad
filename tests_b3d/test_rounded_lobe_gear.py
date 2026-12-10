"""Rounded toy gears through the build123d authoring API and STEP delivery."""

import json

from build123d import Axis, GeomType, Solid, import_step
import pytest

from agentcad.api import rounded_lobe_gear
from agentcad.cli import cli


DIMENSIONS = {
    "root_radius": 15,
    "tip_radius": 20,
    "tooth_width": 6,
    "tip_fillet": 0.8,
    "valley_fillet": 0.6,
    "thickness": 4,
}


@pytest.mark.parametrize("tooth_count", [5, 8, 12, 20])
def test_rounded_lobe_gear_has_all_tips_and_valleys(tooth_count):
    gear = rounded_lobe_gear(tooth_count, **{
        **DIMENSIONS, "tooth_width": min(6, 80 / tooth_count),
    })
    assert isinstance(gear, Solid)
    assert gear.is_valid
    assert gear.volume > 0
    bounds = gear.bounding_box()
    assert bounds.min.Z == pytest.approx(0)
    assert bounds.max.Z == pytest.approx(DIMENSIONS["thickness"])
    assert bounds.max.X == pytest.approx(DIMENSIONS["tip_radius"])
    if tooth_count % 4 == 0:
        assert bounds.size.X == pytest.approx(2 * DIMENSIONS["tip_radius"])
        assert bounds.size.Y == pytest.approx(2 * DIMENSIONS["tip_radius"])

    top = gear.faces().sort_by(Axis.Z)[-1]
    radii = [edge.radius for edge in top.edges() if edge.geom_type == GeomType.CIRCLE]
    for key, count in (
        ("root_radius", tooth_count), ("tip_radius", tooth_count),
        ("tip_fillet", 2 * tooth_count), ("valley_fillet", 2 * tooth_count),
    ):
        assert sum(radius == pytest.approx(DIMENSIONS[key]) for radius in radii) == count


@pytest.mark.parametrize(("tooth_count", "overrides", "message"), [
    (2, {}, "tooth_count"),
    (8.5, {}, "tooth_count"),
    (12, {"tip_radius": 14}, "tip_radius"),
    (12, {"tooth_width": 11}, "tooth_width"),
    (12, {"tip_fillet": 3.5}, "tip_fillet does not fit"),
    (12, {"valley_fillet": 9}, "valley_fillet does not fit"),
    (12, {"thickness": float("nan")}, "thickness"),
    (12, {"thickness": 1e-8}, "try increasing thickness"),
])
def test_rounded_lobe_gear_rejects_incompatible_dimensions(tooth_count, overrides, message):
    with pytest.raises(ValueError, match=message):
        rounded_lobe_gear(tooth_count, **{**DIMENSIONS, **overrides})


def test_rounded_lobe_gear_rejects_near_equal_radii():
    with pytest.raises(ValueError, match="increase the difference between tip_radius and root_radius"):
        rounded_lobe_gear(12, **{**DIMENSIONS, "root_radius": 19.99999995})


def test_documented_rounded_lobe_gear_run_delivers_one_solid(runner, b3d_project):
    script = b3d_project / "gear.py"
    script.write_text(
        "from agentcad.api import rounded_lobe_gear\n"
        "gear = rounded_lobe_gear(12, root_radius=15, tip_radius=20,\n"
        "                        tooth_width=6, tip_fillet=0.8,\n"
        "                        valley_fillet=0.6, thickness=4)\n"
        "show_object(gear)\n"
    )
    result = runner.invoke(cli, ["run", str(script), "--label", "gear",
                                 "--no-preview", "--no-view", "--no-diff", "--no-daemon"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "success"
    delivered = import_step(b3d_project / payload["outputs"]["step"])
    assert delivered.is_valid
    assert len(delivered.solids()) == 1
    bounds = delivered.bounding_box().size
    assert (bounds.X, bounds.Y, bounds.Z) == pytest.approx((40, 40, 4))
