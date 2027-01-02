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

_PRESETS = ("machine.json", "process.json", "filament.json")
_PROJECT_SETTINGS = "Metadata/project_settings.config"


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
    for name in _PRESETS:
        if not (presets_dir / name).is_file():
            raise ValueError(f"Missing Bambu Studio preset: {presets_dir / name}")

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
            detail = (result.stderr or result.stdout).strip()[-600:]
            raise RuntimeError(f"Bambu Studio exited {result.returncode}. {detail}".strip())

        try:
            with ZipFile(staged) as archive:
                settings = json.loads(archive.read(_PROJECT_SETTINGS))
                model = ET.fromstring(archive.read("3D/3dmodel.model"))
                plates = ET.fromstring(archive.read("Metadata/model_settings.config"))
                if model.find("{*}build/{*}item") is None or plates.find("plate/model_instance") is None:
                    raise ValueError("Missing project geometry or plate instances.")
                required_settings = (
                    "printer_model", "printer_settings_id", "print_settings_id", "filament_settings_id",
                )
                if not isinstance(settings, dict) or not all(settings.get(key) for key in required_settings):
                    raise ValueError("Missing printer, process, or filament settings.")
        except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as exc:
            raise RuntimeError(f"Bambu Studio did not produce a complete project: {exc}") from exc
        staged.replace(project_path)
