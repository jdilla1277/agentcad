import json
import re
import sys
from pathlib import Path

import click
from agentcad.project import get_project, project_options, derived_dir

from agentcad.commands._daemon_routing import (
    maybe_route_through_daemon,
    maybe_spawn_daemon_for_next_run,
)
from agentcad.commands._input_recovery import missing_step_payload

VALID_FORMATS = {"stl", "glb", "obj", "3mf"}


def parse_export_formats(formats: str) -> list[str]:
    """Split a comma-separated mesh-format value into trimmed, non-empty
    entries. Dropping empties means a trailing comma (e.g. ``stl,``) doesn't
    leave a blank that gets silently ignored downstream."""
    return [f.strip() for f in formats.split(",") if f.strip()]


def unsupported_export_formats(formats: str) -> list[str]:
    """Return the requested formats that aren't in :data:`VALID_FORMATS`.
    Shared by ``agentcad export`` and ``agentcad run --export`` so both
    reject unknown formats identically."""
    return [f for f in parse_export_formats(formats) if f not in VALID_FORMATS]


# Shared so ``export`` and ``run --export`` report an all-blank format list
# identically. Dropping blanks makes ``stl,`` trim cleanly, but when EVERY entry
# is blank (``--format ","``) the result is an empty list, which would otherwise
# export nothing and still report success.
NO_FORMATS_MESSAGE = "No export formats specified. Supported: stl, glb, obj, 3mf"


def _is_version_dir(directory):
    """Check if directory matches v\\d+_\\w+ pattern and contains meta.json."""
    return bool(re.match(r"v\d+_\w+", directory.name)) and (directory / "meta.json").exists()


@click.command("export")
@click.argument("step_file")
@click.option("--format", "formats", required=True, help="Comma-separated mesh formats: stl, glb, obj, 3mf")
@click.option("--bambu-presets", help="Also save a Bambu Studio project. Requires 3mf and a directory with full machine.json, process.json, and filament.json presets.")
@click.option("--bambu-studio", help="Path to the Bambu Studio CLI executable. Used with --bambu-presets.")
@click.option("--no-daemon", is_flag=True, default=False, help="Skip daemon routing for this run, even if a daemon is running. Useful for debugging.")
@project_options
def export_cmd(step_file, formats, bambu_presets, bambu_studio, no_daemon):
    """Export a STEP file to mesh formats (STL, GLB, OBJ, 3MF).

    Use --bambu-presets to also generate a Bambu Studio print project.
    See agentcad docs export for the MakerWorld workflow.
    """
    # Reject invalid formats before constructing any missing-path retry.
    fmt_list = parse_export_formats(formats)
    if not fmt_list:
        click.echo(json.dumps({
            "command": "export",
            "status": "error",
            "message": NO_FORMATS_MESSAGE,
            "next_actions": ["agentcad export --help"],
        }))
        sys.exit(1)
    invalid = unsupported_export_formats(formats)
    if invalid:
        click.echo(json.dumps({
            "command": "export",
            "status": "error",
            "message": (
                f"Unsupported format(s): {', '.join(invalid)}. Supported: stl, glb, obj, 3mf. "
                "The input is already STEP; a successful run returns it in outputs.step. "
                "Export is only for mesh formats."
            ),
            "next_actions": ["agentcad export --help"],
        }))
        sys.exit(1)

    if (bambu_presets is not None and "3mf" not in fmt_list) or (
        bambu_studio is not None and bambu_presets is None
    ):
        click.echo(json.dumps({
            "command": "export",
            "status": "error",
            "message": "Use --bambu-presets with --format 3mf. --bambu-studio requires --bambu-presets.",
            "next_actions": ["agentcad export --help"],
        }))
        sys.exit(1)

    step_path = Path(step_file)
    if not step_path.is_file():
        click.echo(json.dumps(missing_step_payload("export", step_file, {
            "--format": formats, "--no-daemon": no_daemon,
            "--bambu-presets": bambu_presets, "--bambu-studio": bambu_studio,
        })))
        sys.exit(1)

    # Try routing through daemon. Exits before returning if reachable.
    argv = ["export", step_file, "--format", formats]
    if bambu_presets is not None:
        argv.extend(["--bambu-presets", bambu_presets])
    if bambu_studio is not None:
        argv.extend(["--bambu-studio", bambu_studio])
    maybe_route_through_daemon(argv, no_daemon=no_daemon)

    # Import STEP (silencer + clean errors via shared helper)
    from agentcad.step_io import load_cad_shape

    try:
        topo_shape = load_cad_shape(step_path)
    except ValueError as exc:
        click.echo(json.dumps({
            "command": "export",
            "status": "malformed",
            "message": str(exc),
            "suggestion": "Re-export from your CAD tool; the file may be incomplete or corrupted.",
        }))
        sys.exit(1)
    # Determine output directory
    from agentcad.validation import validate_shape
    from agentcad.written_mesh import validate_written_mesh
    from agentcad.export_validation import mesh_warnings

    validation = validate_shape(topo_shape)
    parent_dir = derived_dir("export", step_path)
    stem = step_path.stem  # e.g. "output"

    # Export each format
    outputs = {}
    mesh_validation = {}

    def fail(fmt, exc):
        description = "Bambu Studio project" if fmt == "bambu_3mf" else fmt.upper()
        click.echo(json.dumps({
            "command": "export", "status": "error", "failed_format": fmt,
            "message": f"Could not write {description}: {exc}",
            "outputs": outputs, "mesh_validation": mesh_validation,
            "is_valid": validation["is_valid"], "validation": validation,
            "warnings": mesh_warnings(mesh_validation),
        }))
        sys.exit(1)

    versioned = _is_version_dir(parent_dir)

    def record(fmt, out_path):
        outputs[fmt] = str(out_path)
        if versioned:
            meta_path = parent_dir / "meta.json"
            meta = json.loads(meta_path.read_text())
            meta.setdefault("outputs", {})[fmt] = f"{parent_dir.name}/{out_path.name}"
            if fmt in mesh_validation:
                meta.setdefault("mesh_validation", {})[fmt] = mesh_validation[fmt]
            meta_path.write_text(json.dumps(meta, indent=2) + "\n")

    for fmt in fmt_list:
        out_path = parent_dir / f"{stem}.{fmt}"
        if get_project().configured:
            out_path = get_project().artifact_path(out_path)
        try:
            if fmt == "stl":
                from agentcad.export import export_stl
                export_stl(topo_shape, str(out_path))
            elif fmt == "glb":
                from agentcad.export import export_glb
                export_glb(topo_shape, str(out_path))
            elif fmt == "obj":
                from agentcad.export import export_obj
                export_obj(topo_shape, str(out_path))
            elif fmt == "3mf":
                from agentcad.export import export_3mf
                export_3mf(topo_shape, out_path)
            if not out_path.is_file():
                raise RuntimeError("Writer did not produce a file.")
        except Exception as exc:
            fail(fmt, exc)
        mesh_validation[fmt] = validate_written_mesh(out_path)
        record(fmt, out_path)

    if bambu_presets is not None:
        from agentcad.bambu_export import export_bambu_project

        project_path = parent_dir / f"{stem}.bambu.3mf"
        if get_project().configured:
            project_path = get_project().artifact_path(project_path)
        try:
            if mesh_validation["3mf"]["is_valid"] is not True:
                raise ValueError("The source 3MF must pass mesh validation. See mesh_validation.3mf.")
            export_bambu_project(outputs["3mf"], project_path, bambu_presets, bambu_studio)
        except (ValueError, RuntimeError, OSError) as exc:
            fail("bambu_3mf", exc)
        record("bambu_3mf", project_path)

    click.echo(json.dumps({
        "command": "export",
        "status": "success",
        "outputs": outputs,
        "is_valid": validation["is_valid"],
        "validation": validation,
        "mesh_validation": mesh_validation,
        "warnings": mesh_warnings(mesh_validation),
    }))

    maybe_spawn_daemon_for_next_run(no_daemon=no_daemon)
