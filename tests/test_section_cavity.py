"""Tests for PR 4 (#332): OCCT B-rep cutaway sectioning, cavity/hollowness evidence,
section CLI/MCP wiring, and the 3-fixture lid discrimination matrix."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from build123d import Box, Pos, Sphere, export_step
from PIL import Image

from agentcad.cli import cli
from agentcad.mcp import server as mcp_server
from agentcad.section import analyze_cavity_evidence, cut_shape_by_section
from agentcad.viewer_config import build_viewer_config, parse_section_spec


def _invoke(runner, *args, code=0):
    result = runner.invoke(cli, list(args))
    assert result.exit_code == code, (result.stdout, result.exception)
    return json.loads(result.stdout)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_dome(radius: float):
    return Sphere(radius) - Pos(0, 0, -radius) * Box(radius * 3, radius * 3, radius * 2)


def _build_three_lid_fixtures(directory: Path) -> dict[str, Path]:
    """Build the three #332 domed-lid fixtures with identical outer silhouettes (R=26 mm, Z in [0, 26]):
    1. hollow_open: 3 mm wall, 23 mm headroom, open underside at Z=0
    2. solid_lookalike: completely solid dome with identical outer silhouette
    3. closed_bottom_void: 3 mm bottom closing plate + 3 mm dome wall enclosing a sealed void
    """
    outer = _make_dome(26.0)
    hollow_open = outer - _make_dome(23.0)
    solid_lookalike = outer
    closed_bottom_void = outer - (Pos(0, 0, 3.0) * _make_dome(20.0))

    paths = {}
    for name, shape in (
        ("hollow_open", hollow_open),
        ("solid_lookalike", solid_lookalike),
        ("closed_bottom_void", closed_bottom_void),
    ):
        out = directory / f"{name}.step"
        export_step(shape, str(out))
        paths[name] = out
    return paths


def _orange_cap_pixel_count(png_path: Path) -> int:
    """Count warm terracotta/amber section-cap pixels in a rendered PNG."""
    with Image.open(png_path) as img:
        rgb = img.convert("RGB")
        pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
        count = 0
        for r, g, b in pixels:
            if r > 120 and r - b > 40:
                count += 1
        return count


def test_parse_section_spec_and_build_viewer_config():
    assert parse_section_spec("x") == {"enabled": True, "axis": "x", "flip": False}
    assert parse_section_spec("Y=12.5") == {"enabled": True, "axis": "y", "flip": False, "offset_mm": 12.5}
    assert parse_section_spec("-z=-3.5") == {"enabled": True, "axis": "z", "flip": True, "offset_mm": -3.5}
    assert parse_section_spec("x=0", flip=True) == {"enabled": True, "axis": "x", "flip": True, "offset_mm": 0.0}
    assert parse_section_spec("-x=0", flip=True) == {"enabled": True, "axis": "x", "flip": False, "offset_mm": 0.0}
    assert parse_section_spec("off") == {"enabled": False}

    for bad in ("", "w", "x=abc", "xy=1", "x=nan", "x=inf"):
        with pytest.raises(ValueError):
            parse_section_spec(bad)
    with pytest.raises(ValueError):
        parse_section_spec("off", flip=True)

    cfg = build_viewer_config(section_spec="x=0", camera_preset="lower_iso")
    assert cfg is not None
    assert cfg["section"] == {"enabled": True, "axis": "x", "offset_mm": 0.0, "flip": False}
    assert cfg["camera"] == {"preset": "lower_iso"}

    cfg_off = build_viewer_config(section_spec="off")
    assert cfg_off["section"] == {"enabled": False}

    # Comment 2 regressions:
    # - Omitting 'enabled' in ViewerConfig.section defaults enabled=True.
    from agentcad.viewer_config import normalize_viewer_config
    norm_partial = normalize_viewer_config({"section": {"axis": "x", "offset_mm": 0.0}})
    assert norm_partial["section"] == {"enabled": True, "axis": "x", "offset_mm": 0.0}

    # - Overriding config_json section with --section x does not leak stale offset_mm.
    cfg_override = build_viewer_config(
        config_json='{"section": {"axis": "z", "offset_mm": 15.0}}',
        section_spec="x",
    )
    assert cfg_override["section"] == {"enabled": True, "axis": "x", "flip": False}
    assert "offset_mm" not in cfg_override["section"]

    # - Passing --no-section-flip / --section-flip alone without a section errors instead of enabling sectioning.
    with pytest.raises(ValueError, match="requires --section"):
        build_viewer_config(section_flip=False)
    with pytest.raises(ValueError, match="requires --section"):
        build_viewer_config(section_flip=True)
    with pytest.raises(ValueError, match="disabled section"):
        build_viewer_config(config_json='{"section": {"enabled": false}}', section_flip=True)


def test_open_top_side_open_and_stepped_cavity_classifications():
    """Comment 1 regressions: open-top bowls/cups, side-opening sleeves, and stepped solids
    are never falsely classified as solid_filled."""
    # 1. Open-top recessed bowl / tray (solid base [-10, 1], open top cavity [1, 10])
    bowl = Box(50, 50, 20) - Pos(0, 0, 6) * Box(44, 44, 10)
    ev_bowl = analyze_cavity_evidence(bowl.wrapped)
    assert ev_bowl["classification"] == "open_cavity"
    assert ev_bowl["opening_direction"] == "+z"
    assert ev_bowl["underside_closure"] == "closed_by_face"
    assert ev_bowl["measured_facts"]["top_cavity_depth_mm"] == pytest.approx(9.0, abs=0.05)
    assert ev_bowl["measured_facts"]["bottom_wall_thickness_at_center_mm"] == pytest.approx(11.0, abs=0.05)
    assert ev_bowl["measured_facts"]["side_wall_thickness_x_mm"] == pytest.approx([3.0, 3.0], abs=0.05)

    # 2. Deep upright hollow cup / scoop holder
    cup = Box(50, 50, 40) - Pos(0, 0, 3) * Box(44, 44, 40)
    ev_cup = analyze_cavity_evidence(cup.wrapped)
    assert ev_cup["classification"] == "open_cavity"
    assert ev_cup["opening_direction"] == "+z"
    assert ev_cup["underside_closure"] == "closed_by_face"
    assert ev_cup["measured_facts"]["top_cavity_depth_mm"] == pytest.approx(37.0, abs=0.05)
    assert ev_cup["measured_facts"]["bottom_wall_thickness_at_center_mm"] == pytest.approx(3.0, abs=0.05)

    # 3. Side-opening sleeve (+X open)
    sleeve = Box(40, 40, 40) - Pos(4, 0, 0) * Box(40, 34, 34)
    ev_sleeve = analyze_cavity_evidence(sleeve.wrapped)
    assert ev_sleeve["classification"] == "open_cavity"
    assert ev_sleeve["opening_direction"] == "+x"
    assert ev_sleeve["underside_closure"] == "closed_by_face"

    # 4. Stepped solid (center height 10 mm < overall bbox height 18 mm)
    stepped = Box(50, 50, 10) + Pos(18, 18, 8) * Box(10, 10, 10)
    ev_stepped = analyze_cavity_evidence(stepped.wrapped)
    assert ev_stepped["classification"] == "indeterminate"
    assert "from Z=-5 mm to Z=13 mm" not in ev_stepped["summary"]


def test_three_lid_fixtures_cavity_and_section_discrimination(isolated_dir):
    """#332: Saved-geometry cavity analysis and B-rep sectioning cleanly separate
    open hollow lid, solid lookalike, and closed-bottom sealed internal void."""
    from agentcad.step_io import load_cad_shape

    fixtures = _build_three_lid_fixtures(isolated_dir)
    shapes = {name: load_cad_shape(path) for name, path in fixtures.items()}

    # 1. Truly hollow open domed lid
    ev_hollow = analyze_cavity_evidence(shapes["hollow_open"])
    assert ev_hollow["provenance"] == "saved_brep_geometry"
    assert ev_hollow["classification"] == "open_cavity"
    assert ev_hollow["underside_closure"] == "open"
    assert ev_hollow["internal_void_shell_count"] == 0
    assert ev_hollow["measured_facts"]["underside_cavity_headroom_mm"] == pytest.approx(23.0, abs=0.05)
    assert ev_hollow["measured_facts"]["top_wall_thickness_at_center_mm"] == pytest.approx(3.0, abs=0.05)
    assert ev_hollow["measured_facts"]["bottom_wall_thickness_at_center_mm"] == 0.0

    # 2. Solid lookalike with identical outer silhouette
    ev_solid = analyze_cavity_evidence(shapes["solid_lookalike"])
    assert ev_solid["classification"] == "solid_filled"
    assert ev_solid["underside_closure"] == "closed_by_face"
    assert ev_solid["internal_void_shell_count"] == 0
    assert ev_solid["measured_facts"]["center_z_air_intervals_mm"] == []
    assert ev_solid["measured_facts"]["center_solid_height_mm"] == pytest.approx(26.0, abs=0.05)

    # 3. Closed-bottom domed lid (sealed internal void)
    ev_sealed = analyze_cavity_evidence(shapes["closed_bottom_void"])
    assert ev_sealed["classification"] == "sealed_internal_void"
    assert ev_sealed["underside_closure"] == "closed_by_face"
    assert ev_sealed["internal_void_shell_count"] == 1
    assert ev_sealed["measured_facts"]["bottom_wall_thickness_at_center_mm"] == pytest.approx(3.0, abs=0.05)
    assert ev_sealed["measured_facts"]["internal_cavity_headroom_mm"] == pytest.approx(20.0, abs=0.05)
    assert ev_sealed["measured_facts"]["top_wall_thickness_at_center_mm"] == pytest.approx(3.0, abs=0.05)

    # Exact B-rep section areas separate all three fixtures unambiguously.
    cut_hollow = cut_shape_by_section(shapes["hollow_open"], axis="x", offset_mm=0.0)
    cut_solid = cut_shape_by_section(shapes["solid_lookalike"], axis="x", offset_mm=0.0)
    cut_sealed = cut_shape_by_section(shapes["closed_bottom_void"], axis="x", offset_mm=0.0)

    assert cut_hollow["metadata"]["cut_area_mm2"] == pytest.approx(230.91, abs=1.0)
    assert cut_solid["metadata"]["cut_area_mm2"] == pytest.approx(1061.86, abs=1.0)
    assert cut_sealed["metadata"]["cut_area_mm2"] == pytest.approx(433.54, abs=1.0)
    assert cut_sealed["metadata"]["cut_wire_count"] == 2
    assert cut_hollow["cap_shape"] is not None
    assert cut_solid["cap_shape"] is not None
    assert cut_sealed["cap_shape"] is not None

    # Section plane outside the model on the removed side fails clearly.
    with pytest.raises(ValueError, match="removes the entire model"):
        cut_shape_by_section(shapes["hollow_open"], axis="x", offset_mm=-30.0)


def test_cli_render_section_and_inspect_cavity_preserve_saved_model(runner, isolated_dir, monkeypatch):
    """CLI `render --section` and `inspect --cavity` prove geometry facts, render
    distinct cutaway/underside PNGs, and never mutate saved STEP files."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    _invoke(runner, "init", "--name", "cavity-cli", "--no-agent-setup")
    fixtures = _build_three_lid_fixtures(isolated_dir)
    hashes_before = {name: _sha256(path) for name, path in fixtures.items()}

    # 1. inspect --cavity across all 3 fixtures
    insp_hollow = _invoke(runner, "inspect", str(fixtures["hollow_open"]), "--cavity", "--no-daemon")
    assert insp_hollow["cavity_evidence"]["classification"] == "open_cavity"
    assert insp_hollow["cavity_evidence"]["underside_closure"] == "open"
    assert any("--section" in a for a in insp_hollow["next_actions"])

    insp_solid = _invoke(runner, "inspect", str(fixtures["solid_lookalike"]), "--cavity", "--no-daemon")
    assert insp_solid["cavity_evidence"]["classification"] == "solid_filled"

    insp_sealed = _invoke(runner, "inspect", str(fixtures["closed_bottom_void"]), "--cavity", "--no-daemon")
    assert insp_sealed["cavity_evidence"]["classification"] == "sealed_internal_void"
    assert insp_sealed["cavity_evidence"]["internal_void_shell_count"] == 1

    # Plain inspect (without --cavity) also warns on sealed internal voids.
    plain_sealed = _invoke(runner, "inspect", str(fixtures["closed_bottom_void"]), "--no-daemon")
    assert plain_sealed["shell_count"] == 2
    assert any("sealed internal void" in note.lower() for note in plain_sealed.get("notes", []))

    # 2. render --section + lower_iso + bottom on hollow vs solid lookalike
    ren_hollow = _invoke(
        runner, "render", str(fixtures["hollow_open"]),
        "--view", "iso,bottom,lower_iso", "--section", "x=0", "--no-daemon",
    )
    assert ren_hollow["section"]["axis"] == "x"
    assert ren_hollow["section"]["offset_mm"] == 0.0
    assert ren_hollow["cavity_evidence"]["classification"] == "open_cavity"
    assert set(ren_hollow["renders"].keys()) == {"iso", "bottom", "lower_iso"}
    for png_str in ren_hollow["renders"].values():
        p = Path(png_str)
        assert p.is_file() and p.stat().st_size > 1000
        assert p.parent.name == "sections"

    ren_solid = _invoke(
        runner, "render", str(fixtures["solid_lookalike"]),
        "--view", "iso", "--section", "x=0", "--no-daemon",
    )
    assert ren_solid["cavity_evidence"]["classification"] == "solid_filled"

    # Visual cross-section evidence: solid cut cap has far more orange cap pixels than hollow 3 mm wall,
    # and lower_iso looks from (+X, -Y, -Z) so it shows the +X cutaway and underside simultaneously.
    solid_cap_px = _orange_cap_pixel_count(Path(ren_solid["renders"]["iso"]))
    hollow_cap_px = _orange_cap_pixel_count(Path(ren_hollow["renders"]["iso"]))
    hollow_lower_iso_cap_px = _orange_cap_pixel_count(Path(ren_hollow["renders"]["lower_iso"]))
    assert solid_cap_px > hollow_cap_px * 2.0, (
        f"Expected solid cutaway cap ({solid_cap_px} px) to be >2x hollow wall cap ({hollow_cap_px} px)"
    )
    assert hollow_lower_iso_cap_px > 4000, (
        f"Expected lower_iso cutaway to face the +X cut cap, got only {hollow_lower_iso_cap_px} orange px"
    )

    # 3. view --section and viewer configure --section persist ViewerConfig without mutating STEP.
    viewed = _invoke(
        runner, "view", str(fixtures["hollow_open"]),
        "--section", "x=0", "--camera", "lower_iso",
        "--note", "Sliced to verify 3 mm wall and open underside",
        "--no-open",
    )
    assert viewed["viewer_config"]["section"] == {
        "enabled": True, "axis": "x", "offset_mm": 0.0, "flip": False,
    }
    assert viewed["viewer_config"]["camera"] == {"preset": "lower_iso"}

    configured = _invoke(
        runner, "viewer", "configure",
        "--section", "z=10", "--section-flip", "--no-open",
    )
    assert configured["viewer_config"]["section"] == {
        "enabled": True, "axis": "z", "offset_mm": 10.0, "flip": True,
    }

    # Saved STEP files were never modified by inspection, rendering, or viewing.
    for name, path in fixtures.items():
        assert _sha256(path) == hashes_before[name]


def test_mcp_render_section_and_inspect_cavity(isolated_dir, monkeypatch):
    """MCP `render(..., section=...)`, `inspect(..., cavity=True)`, and `viewer(config=...)`
    round-trip saved-geometry cutaway evidence cleanly."""
    monkeypatch.setenv("AGENTCAD_VIEWER_HOME", str(isolated_dir / "runtime"))
    from click.testing import CliRunner

    _invoke(CliRunner(), "init", "--name", "cavity-mcp", "--no-agent-setup")
    fixtures = _build_three_lid_fixtures(isolated_dir)

    insp = mcp_server.inspect(
        file=str(fixtures["closed_bottom_void"]),
        cwd=str(isolated_dir),
        cavity=True,
    )
    insp_data = insp if isinstance(insp, dict) else insp.structuredContent
    assert insp_data["status"] == "success"
    assert insp_data["cavity_evidence"]["classification"] == "sealed_internal_void"

    ren = mcp_server.render(
        step_file=str(fixtures["hollow_open"]),
        view="iso,lower_iso",
        cwd=str(isolated_dir),
        section="x=0",
    )
    ren_data = ren if isinstance(ren, dict) else ren.structuredContent
    assert ren_data["status"] == "success"
    assert ren_data["section"]["axis"] == "x"
    assert ren_data["cavity_evidence"]["classification"] == "open_cavity"
