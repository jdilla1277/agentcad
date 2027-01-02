"""`agentcad export` against STEPs produced by the build123d runtime.

Mirrors tests/test_export_cmd.py. The export command is runtime-
agnostic (it reads a STEP file, not a script), but it needs to work
on STEPs that the build123d runner produced — which use build123d's
native `export_step` writer, not CadQuery's. This file proves the
handoff.
"""

from __future__ import annotations

import json
from pathlib import Path

from agentcad.cli import cli


B3D_BOX = "from build123d import Box\nshow_object(Box(10, 10, 10))\n"


def _setup_step(runner, isolated_dir):
    runner.invoke(cli, ["init", "--name", "p", "--runtime", "build123d"])
    (isolated_dir / "s.py").write_text(B3D_BOX)
    runner.invoke(cli, ["run", "s.py", "--output", "box", "--no-preview"])
    return isolated_dir / "v1_box" / "output.step"


def test_export_stl(runner, isolated_dir):
    step = _setup_step(runner, isolated_dir)
    r = runner.invoke(cli, ["export", str(step), "--format", "stl"])
    assert r.exit_code == 0, r.output
    parsed = json.loads(r.stdout)
    assert parsed["status"] == "success"
    assert Path(parsed["outputs"]["stl"]).exists()
    assert Path(parsed["outputs"]["stl"]).stat().st_size > 0


def test_export_glb(runner, isolated_dir):
    step = _setup_step(runner, isolated_dir)
    r = runner.invoke(cli, ["export", str(step), "--format", "glb"])
    assert r.exit_code == 0, r.output
    parsed = json.loads(r.stdout)
    assert Path(parsed["outputs"]["glb"]).exists()


def test_export_obj(runner, isolated_dir):
    step = _setup_step(runner, isolated_dir)
    r = runner.invoke(cli, ["export", str(step), "--format", "obj"])
    assert r.exit_code == 0, r.output
    parsed = json.loads(r.stdout)
    assert Path(parsed["outputs"]["obj"]).exists()


def test_export_multiple_formats(runner, isolated_dir):
    step = _setup_step(runner, isolated_dir)
    r = runner.invoke(cli, ["export", str(step), "--format", "stl,glb,obj,3mf"])
    assert r.exit_code == 0, r.output
    parsed = json.loads(r.stdout)
    for fmt in ("stl", "glb", "obj", "3mf"):
        assert fmt in parsed["outputs"]
        assert Path(parsed["outputs"][fmt]).exists()


def test_export_missing_step(runner, isolated_dir):
    r = runner.invoke(cli, ["export", "nope.step", "--format", "stl"])
    parsed = json.loads(r.stdout)
    assert r.exit_code == 1
    assert parsed["status"] == "error"


def test_export_preserves_geometry(runner, isolated_dir):
    """STL produced from a b3d STEP should have the same triangle count
    scale as a CadQuery STEP of the same shape — sanity check that the
    mesh pipeline handles b3d-produced geometry without silent corruption."""
    step = _setup_step(runner, isolated_dir)
    r = runner.invoke(cli, ["export", str(step), "--format", "stl"])
    parsed = json.loads(r.stdout)
    stl_path = Path(parsed["outputs"]["stl"])
    # A 10x10x10 box's STL is small but nonzero. Upper bound catches any
    # pathological tessellation blowup.
    assert 200 < stl_path.stat().st_size < 200_000


def test_run_3mf_preserves_touching_solids_and_dimensions(runner, isolated_dir):
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile

    init = runner.invoke(cli, ["init", "--name", "p", "--runtime", "build123d",
                               "--build-dir", "build"])
    assert init.exit_code == 0, init.output
    (isolated_dir / "s.py").write_text(
        "from build123d import Box, Cylinder, Compound, Align, Axis\n"
        "box = Box(8, 12, 5, align=(Align.MIN, Align.MIN, Align.MIN))\n"
        "box = box.rotate(Axis.Z, 90).translate((12, 0, 0))\n"
        "cylinder = Cylinder(3, 7, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "show_object(Compound(children=[box, cylinder.translate((15, 4, 0))]))\n"
    )
    run = runner.invoke(cli, ["run", "s.py", "--label", "parts", "--no-preview",
                              "--export", "3mf", "--build-dir", "build"])
    assert run.exit_code == 0, run.output
    result = json.loads(run.stdout)
    path = Path(result["outputs"]["3mf"])
    assert path.is_file()
    report = result["mesh_validation"]["3mf"]
    assert report["is_valid"] is True, report
    assert report["layers"]["mesh_manifold"]["component_count"] == 2

    with ZipFile(path) as archive:
        assert not any(name.startswith("Metadata/") for name in archive.namelist())
        model = ET.fromstring(archive.read("3D/3dmodel.model"))
    assert model.attrib["unit"] == "millimeter"
    objects = model.findall("./{*}resources/{*}object")
    items = model.findall("./{*}build/{*}item")
    assert len(objects) == len(items) == 2
    vertices = objects[0].findall("./{*}mesh/{*}vertices/{*}vertex")
    assert len(vertices) == 8
    for axis, extent in zip("xyz", (12, 8, 5)):
        coords = [float(vertex.attrib[axis]) for vertex in vertices]
        assert abs(min(coords)) < 1e-8
        assert abs(max(coords) - extent) < 1e-8


def test_3mf_export_preserves_geometry_if_bambu_fails(runner, isolated_dir, monkeypatch):
    step = _setup_step(runner, isolated_dir)

    def fail(mesh_path, project_path, presets_dir, executable):
        assert Path(mesh_path).is_file()
        assert presets_dir == "my-presets"
        raise RuntimeError("The slicer could not load the presets.")

    monkeypatch.setattr("agentcad.bambu_export.export_bambu_project", fail)
    result = runner.invoke(cli, ["export", str(step), "--format", "3mf",
                                 "--bambu-presets", "my-presets"])
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert data["failed_format"] == "bambu_3mf"
    assert "could not load the presets" in data["message"]
    assert Path(data["outputs"]["3mf"]).is_file()
    assert data["mesh_validation"]["3mf"]["is_valid"] is True
    assert "bambu_3mf" not in data["outputs"]


def _write_flattened_presets(directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "machine.json").write_text(json.dumps({
        "printable_area": ["0x0", "256x0", "256x256", "0x256"],
        "machine_start_gcode": "; start",
    }))
    (directory / "process.json").write_text(json.dumps({
        "layer_height": "0.2",
    }))
    (directory / "filament.json").write_text(json.dumps({
        "nozzle_temperature": ["220"],
    }))


def test_export_bambu_project_updates_version_outputs(runner, isolated_dir, monkeypatch):
    from types import SimpleNamespace
    from zipfile import ZipFile

    from agentcad import bambu_export

    step = _setup_step(runner, isolated_dir)
    _write_flattened_presets(isolated_dir / "A1 presets")

    def save_project(argv, *, cwd, **kwargs):
        assert Path(argv[-1]).is_file()
        assert (cwd / "machine.json").is_file()
        archive_path = argv[argv.index("--export-3mf") + 1]
        with ZipFile(archive_path, "w") as archive:
            archive.writestr("3D/3dmodel.model", '<model><build><item objectid="2"/></build></model>')
            archive.writestr(
                "Metadata/model_settings.config",
                '<config><object id="2"/><plate><model_instance>'
                '<metadata key="object_id" value="2"/></model_instance></plate></config>',
            )
            archive.writestr("Metadata/project_settings.config", json.dumps({
                "printer_model": "Bambu Lab A1",
                "printer_settings_id": "Bambu Lab A1 0.4 nozzle",
                "print_settings_id": "0.20mm Standard @BBL A1",
                "filament_settings_id": ["Bambu PLA Basic @BBL A1"],
            }))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bambu_export, "subprocess", SimpleNamespace(run=save_project))
    monkeypatch.setattr(bambu_export, "_find_studio", lambda executable: "bambu-studio")
    result = runner.invoke(cli, ["export", str(step), "--format", "3mf",
                                 "--bambu-presets", "A1 presets"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    project = Path(data["outputs"]["bambu_3mf"])
    assert project.name == "output.bambu.3mf"
    assert project.is_file()
    assert data["mesh_validation"]["3mf"]["is_valid"] is True
    meta = json.loads((step.parent / "meta.json").read_text())
    assert meta["outputs"]["bambu_3mf"] == "v1_box/output.bambu.3mf"


def test_export_3mf_skips_collapsed_pole_triangles(tmp_path):
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile

    from build123d import Box, Cone, Sphere, fillet

    from agentcad.export import export_3mf
    from agentcad.written_mesh import validate_written_mesh

    shapes = {
        "filleted_box": fillet(Box(20, 20, 20).edges(), 3),
        "sphere": Sphere(10),
        "cone": Cone(10, 0, 20),
    }
    for name, shape in shapes.items():
        path = tmp_path / f"{name}.3mf"
        export_3mf(shape.wrapped, path)
        report = validate_written_mesh(path)
        assert report["is_valid"] is True, (name, report)
        assert report["watertight"] is True, (name, report)
        assert report["manifold"] is True, (name, report)
        assert report["layers"]["mesh_manifold"]["degenerate_triangle_count"] == 0, (name, report)

        with ZipFile(path) as archive:
            model = ET.fromstring(archive.read("3D/3dmodel.model"))
        tris = model.findall(".//{*}triangle")
        assert tris, name
        for tri in tris:
            v1, v2, v3 = tri.attrib["v1"], tri.attrib["v2"], tri.attrib["v3"]
            assert len({v1, v2, v3}) == 3, (name, tri.attrib)


def test_bambu_export_rejects_unflattened_and_incomplete_presets(tmp_path, monkeypatch):
    import pytest

    from agentcad import bambu_export

    mesh = tmp_path / "model.3mf"
    mesh.write_bytes(b"placeholder")
    monkeypatch.setattr(bambu_export, "_find_studio", lambda executable: "bambu-studio")

    def should_not_run(*args, **kwargs):
        raise AssertionError("Bambu Studio should not run on invalid presets")

    monkeypatch.setattr(bambu_export, "subprocess", type("S", (), {"run": staticmethod(should_not_run)}))

    inherited = tmp_path / "inherited"
    _write_flattened_presets(inherited)
    machine = json.loads((inherited / "machine.json").read_text())
    machine["inherits"] = "fdm_bbl_3dp_001_common"
    (inherited / "machine.json").write_text(json.dumps(machine))
    with pytest.raises(ValueError, match="inherits"):
        bambu_export.export_bambu_project(mesh, tmp_path / "out.bambu.3mf", inherited)

    incomplete = tmp_path / "incomplete"
    _write_flattened_presets(incomplete)
    (incomplete / "process.json").write_text(json.dumps({"name": "override only"}))
    with pytest.raises(ValueError, match="layer_height"):
        bambu_export.export_bambu_project(mesh, tmp_path / "out.bambu.3mf", incomplete)


def test_bambu_export_rejects_unplated_multipart_objects(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from zipfile import ZipFile

    import pytest

    from agentcad import bambu_export

    presets = tmp_path / "presets"
    _write_flattened_presets(presets)
    mesh = tmp_path / "model.3mf"
    mesh.write_bytes(b"placeholder")

    def save_partial_plate(argv, *, cwd, **kwargs):
        archive_path = argv[argv.index("--export-3mf") + 1]
        with ZipFile(archive_path, "w") as archive:
            archive.writestr(
                "3D/3dmodel.model",
                '<model><build><item objectid="2"/><item objectid="4"/></build></model>',
            )
            archive.writestr(
                "Metadata/model_settings.config",
                '<config><object id="2"/><object id="4"/><plate><model_instance>'
                '<metadata key="object_id" value="2"/></model_instance></plate></config>',
            )
            archive.writestr("Metadata/project_settings.config", json.dumps({
                "printer_model": "Bambu Lab A1",
                "printer_settings_id": "Bambu Lab A1 0.4 nozzle",
                "print_settings_id": "0.20mm Standard @BBL A1",
                "filament_settings_id": ["Bambu PLA Basic @BBL A1"],
            }))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bambu_export, "subprocess", SimpleNamespace(run=save_partial_plate))
    monkeypatch.setattr(bambu_export, "_find_studio", lambda executable: "bambu-studio")
    with pytest.raises(RuntimeError, match="plated build item"):
        bambu_export.export_bambu_project(mesh, tmp_path / "out.bambu.3mf", presets)


def test_bambu_export_includes_stdout_when_stderr_has_warnings(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest

    from agentcad import bambu_export

    presets = tmp_path / "presets"
    _write_flattened_presets(presets)
    mesh = tmp_path / "model.3mf"
    mesh.write_bytes(b"placeholder")

    def fail_with_both_streams(argv, *, cwd, **kwargs):
        return SimpleNamespace(
            returncode=1,
            stderr="Gtk-WARNING **: theme parsing warning\n",
            stdout="[2027-01-02] [error] Failed to parse filament.json\n",
        )

    monkeypatch.setattr(bambu_export, "subprocess", SimpleNamespace(run=fail_with_both_streams))
    monkeypatch.setattr(bambu_export, "_find_studio", lambda executable: "bambu-studio")
    with pytest.raises(RuntimeError, match=r"Failed to parse filament\.json"):
        bambu_export.export_bambu_project(mesh, tmp_path / "out.bambu.3mf", presets)
