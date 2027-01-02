"""Build a print project with the installed Bambu Studio slicer."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

_PRESETS = {
    "machine.json": ("printable_area", "machine_start_gcode"),
    "process.json": ("layer_height",),
    "filament.json": ("nozzle_temperature",),
}
_PROJECT_SETTINGS = "Metadata/project_settings.config"


def _has_value(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value) and all(_has_value(item) for item in value)
    return bool(value)


def _validate_preset(path, required_keys):
    if not path.is_file():
        raise ValueError(f"Missing Bambu Studio preset: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid Bambu Studio preset JSON ({path.name}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Bambu Studio preset {path.name} must be a JSON object.")
    inherits = data.get("inherits")
    if isinstance(inherits, str) and inherits.strip() or (inherits and not isinstance(inherits, str)):
        raise ValueError(
            f"Bambu Studio preset {path.name} sets inherits={inherits!r}. "
            "Bambu Studio CLI does not resolve inherited presets; provide a flattened "
            "preset with inherited values merged and 'inherits' removed or empty."
        )
    missing = [key for key in required_keys if not _has_value(data.get(key))]
    if missing:
        raise ValueError(
            f"Incomplete Bambu Studio preset {path.name}: missing {', '.join(missing)}. "
            "Provide a full flattened preset, not an override file."
        )


def _find_studio(executable):
    candidates = [executable] if executable else ["bambu-studio", "BambuStudio"]
    if not executable and sys.platform == "darwin":
        candidates.append("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio")
    for candidate in candidates:
        path = shutil.which(os.path.expanduser(candidate))
        if path:
            return str(Path(path).resolve())
    raise ValueError("Bambu Studio CLI not found. Set --bambu-studio to its executable.")


def export_bambu_project(mesh_path, project_path, presets_dir, executable=None):
    """Arrange a validated mesh and save a project using explicit slicer presets."""
    studio = _find_studio(executable)
    mesh_path = Path(mesh_path).resolve()
    project_path = Path(project_path)
    presets_dir = Path(presets_dir).expanduser()
    for name, required_keys in _PRESETS.items():
        _validate_preset(presets_dir / name, required_keys)

    with TemporaryDirectory(prefix=".agentcad-bambu-", dir=project_path.parent) as temp:
        work = Path(temp).resolve()
        data_dir = work / "studio"
        data_dir.mkdir()
        for name in _PRESETS:
            shutil.copyfile(presets_dir / name, work / name)
        staged = work / project_path.name
        argv = [
            studio, "--datadir", str(data_dir), "--debug", "1", "--arrange", "1",
            "--ensure-on-bed", "--load-settings", "machine.json;process.json",
            "--load-filaments", "filament.json", "--export-3mf", str(staged), str(mesh_path),
        ]
        try:
            result = subprocess.run(
                argv, cwd=work, capture_output=True, text=True, errors="replace", timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Bambu Studio timed out after 120 seconds.") from exc
        if result.returncode:
            detail = "\n".join(
                part.strip() for part in (result.stderr, result.stdout) if part and part.strip()
            )[-600:]
            raise RuntimeError(f"Bambu Studio exited {result.returncode}. {detail}".strip())

        try:
            with ZipFile(staged) as archive:
                settings = json.loads(archive.read(_PROJECT_SETTINGS))
                model = ET.fromstring(archive.read("3D/3dmodel.model"))
                plates = ET.fromstring(archive.read("Metadata/model_settings.config"))
                items = model.findall("{*}build/{*}item")
                instances = plates.findall("plate/model_instance")
                if not items or not instances:
                    raise ValueError("Missing project geometry or plate instances.")
                if len(instances) != len(items):
                    raise ValueError(
                        f"Expected {len(items)} plated build item(s), found {len(instances)}."
                    )
                expected_ids = {
                    obj_id for obj_id in (item.get("objectid") for item in items) if obj_id
                } | {
                    obj_id for obj_id in (obj.get("id") for obj in plates.findall("object")) if obj_id
                }
                plated_ids = {
                    md.get("value")
                    for inst in instances
                    for md in inst.findall("metadata")
                    if md.get("key") == "object_id" and md.get("value")
                }
                if expected_ids and not expected_ids.issubset(plated_ids):
                    missing = sorted(expected_ids - plated_ids)
                    raise ValueError(
                        f"Unplated project object(s): {', '.join(missing)}."
                    )
                required_settings = (
                    "printer_model", "printer_settings_id", "print_settings_id", "filament_settings_id",
                )
                if not isinstance(settings, dict) or not all(settings.get(key) for key in required_settings):
                    raise ValueError("Missing printer, process, or filament settings.")
        except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as exc:
            raise RuntimeError(f"Bambu Studio did not produce a complete project: {exc}") from exc
        staged.replace(project_path)
