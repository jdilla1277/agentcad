"""Private subprocess boundary for OCCT's Linux graphics calls."""

import json
import subprocess
import sys
from pathlib import Path
from subprocess import run as _run_render_process
from tempfile import TemporaryDirectory

_OPERATIONS = frozenset({
    "render_shape", "render_shape_custom", "render_shape_batch",
    "render_geometry_sheet", "_render_part_previews",
})
_TIMEOUT_S = 90


def render_in_worker(operation, arguments):
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    from agentcad.native_io import silence_native_stdout
    from agentcad.render import RenderCaptureError, RenderUnavailableError
    from agentcad.validation import _worker_env

    with TemporaryDirectory(prefix="agentcad-render-") as directory:
        root = Path(directory)
        shapes = {}

        def encode(value):
            if isinstance(value, Path):
                return str(value)
            if isinstance(value, TopoDS_Shape):
                key = id(value)
                if key not in shapes:
                    name = f"shape-{len(shapes)}.brep"
                    with silence_native_stdout():
                        if not BRepTools.Write_s(value, str(root / name)):
                            raise RenderCaptureError("Could not transfer CAD geometry to the PNG renderer.")
                    shapes[key] = name
                return {"__render_brep__": shapes[key]}
            raise TypeError(f"Unsupported render argument: {type(value).__name__}")

        (root / "request.json").write_text(json.dumps({
            "operation": operation, "arguments": arguments,
        }, default=encode), encoding="utf-8")
        try:
            completed = _run_render_process(
                [sys.executable, "-m", "agentcad.render_worker", str(root)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                errors="replace", timeout=_TIMEOUT_S, env=_worker_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RenderUnavailableError(f"PNG renderer timed out after {_TIMEOUT_S}s.") from exc
        except OSError as exc:
            raise RenderUnavailableError(f"Could not start the PNG renderer: {exc}") from exc

        response = root / "response.json"
        if completed.returncode != 0 or not response.is_file():
            detail = completed.stdout.strip()[-800:]
            status = (
                f"signal {-completed.returncode}" if completed.returncode < 0
                else f"exit status {completed.returncode}"
            )
            message = f"PNG renderer stopped before completing ({status})."
            raise RenderUnavailableError(f"{message} {detail}".strip())
        reply = json.loads(response.read_text(encoding="utf-8"))
        if reply.get("error") == "unavailable":
            raise RenderUnavailableError(reply["message"])
        if reply.get("error") == "capture":
            raise RenderCaptureError(reply["message"])
        return reply["result"]


def main(directory):
    from agentcad import render
    from agentcad.step_io import _load_brep_topods

    root = Path(directory)
    shapes = {}

    def decode(value):
        if set(value) == {"__render_brep__"}:
            name = value["__render_brep__"]
            if name not in shapes:
                # Render inputs include isolated edges and vertices used as
                # highlights. They are valid BReps even without any faces.
                shape = _load_brep_topods(root / name)
                if shape.IsNull():
                    raise ValueError(f"Render input {name} contains a null shape.")
                shapes[name] = shape
            return shapes[name]
        return value

    try:
        request = json.loads((root / "request.json").read_text(encoding="utf-8"), object_hook=decode)
        operation = request["operation"]
        if operation not in _OPERATIONS:
            raise ValueError(f"Unknown PNG rendering operation: {operation}")
        result = getattr(render, operation).__wrapped__(**request["arguments"])
        response = {"result": result}
    except render.RenderUnavailableError as exc:
        response = {"error": "unavailable", "message": str(exc)}
    except Exception as exc:
        response = {"error": "capture", "message": f"{type(exc).__name__}: {exc}"}
    (root / "response.json").write_text(json.dumps(response), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
