import ctypes
import inspect
import math
import os
import sys
import threading
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

from OCP.AIS import AIS_InteractiveContext, AIS_Shape
from OCP.Aspect import Aspect_DisplayConnection, Aspect_NeutralWindow
from OCP.Graphic3d import (
    Graphic3d_MaterialAspect,
    Graphic3d_NameOfMaterial_Plastered,
    Graphic3d_NameOfMaterial_Silver,
)
from OCP.Image import Image_AlienPixMap
from OCP.OpenGl import OpenGl_GraphicDriver
from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
from OCP.TCollection import TCollection_AsciiString
from OCP.V3d import (
    V3d_AmbientLight,
    V3d_DirectionalLight,
    V3d_TypeOfOrientation_Zup_AxoRight,
    V3d_TypeOfOrientation_Zup_Back,
    V3d_TypeOfOrientation_Zup_Bottom,
    V3d_TypeOfOrientation_Zup_Front,
    V3d_TypeOfOrientation_Zup_Left,
    V3d_TypeOfOrientation_Zup_Right,
    V3d_TypeOfOrientation_Zup_Top,
    V3d_Viewer,
)
from OCP.gp import gp_Dir

from agentcad.export import _GLB_PALETTE, _parse_color
from agentcad.view_spec import ALL_VIEWS, NAMED_VIEWS, parse_view_spec

VIEWS = {
    "front": V3d_TypeOfOrientation_Zup_Front,
    "back": V3d_TypeOfOrientation_Zup_Back,
    "left": V3d_TypeOfOrientation_Zup_Left,
    "right": V3d_TypeOfOrientation_Zup_Right,
    "top": V3d_TypeOfOrientation_Zup_Top,
    "bottom": V3d_TypeOfOrientation_Zup_Bottom,
    "iso": V3d_TypeOfOrientation_Zup_AxoRight,
}


class RenderUnavailableError(RuntimeError):
    """Raised when the platform graphics backend cannot initialize."""


class RenderCaptureError(RuntimeError):
    """Raised when the graphics backend cannot produce the requested PNG."""


def _linux_render_unavailable_error(exc):
    return RenderUnavailableError(
        "Linux PNG rendering requires an accessible X11/GLX display. "
        "Run from an X11/XWayland session, or use "
        "`xvfb-run -a agentcad ...` in a headless session. "
        f"Graphics initialization failed: {type(exc).__name__}: {exc}"
    )


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


_X_ERROR_HANDLER = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_XErrorEvent)
)
_X_ERROR_HANDLER_LOCK = threading.Lock()
_ISOLATE_NATIVE_RENDER = sys.platform.startswith("linux")


def _x11_error_setter():
    set_handler = ctypes.CDLL("libX11.so.6").XSetErrorHandler
    set_handler.argtypes = [ctypes.c_void_p]
    set_handler.restype = ctypes.c_void_p
    return set_handler


def _guard_linux_graphics_setup(setup):
    @wraps(setup)
    def guarded(*args, **kwargs):
        if not sys.platform.startswith("linux"):
            return setup(*args, **kwargs)

        try:
            set_handler = _x11_error_setter()
        except (OSError, AttributeError) as exc:
            raise _linux_render_unavailable_error(exc) from exc
        render_thread = threading.get_ident()
        x11_errors = []
        previous = None

        @_X_ERROR_HANDLER
        def capture_error(display, event):
            if threading.get_ident() != render_thread:
                # Xlib's handler is process-wide. Preserve the host's
                # handling for X11 calls on other threads.
                return _X_ERROR_HANDLER(previous)(display, event) if previous else 0
            if not x11_errors:
                error = event.contents
                message = (
                    f"X11 error {error.error_code} on request "
                    f"{error.request_code}.{error.minor_code} "
                    f"(resource {error.resourceid:#x})"
                )
                x11_errors.append(message)
                # The worker may fault in OCCT before setup can raise in Python.
                print(message, file=sys.stderr, flush=True)
            return 0

        with _X_ERROR_HANDLER_LOCK:
            previous = set_handler(ctypes.cast(capture_error, ctypes.c_void_p))
            try:
                result = setup(*args, **kwargs)
            except Exception as exc:
                if not x11_errors:
                    raise
                detail = f"{x11_errors[0]}; {exc.__cause__ or exc}"
                raise _linux_render_unavailable_error(RuntimeError(detail)) from exc
            finally:
                set_handler(previous)
        if x11_errors:
            raise _linux_render_unavailable_error(RuntimeError(x11_errors[0]))
        return result

    return guarded


def _create_graphics_driver(display_connection, sync_for_setup):
    if not sync_for_setup:
        return OpenGl_GraphicDriver(display_connection)
    # OCCT calls XSynchronize on its own display in this constructor.
    # Keep setup requests synchronous even if a later setup step raises.
    os.environ["CSF_GraphicSync"] = "1"
    try:
        return OpenGl_GraphicDriver(display_connection)
    finally:
        del os.environ["CSF_GraphicSync"]


def _x11_display_pointer(driver):
    context = driver.GetSharedContext()
    capsule = context.GetDisplay() if context is not None else None
    if capsule is None:
        return None
    get_pointer = ctypes.pythonapi.PyCapsule_GetPointer
    get_pointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
    get_pointer.restype = ctypes.c_void_p
    return get_pointer(capsule, None)


def _finish_synchronous_setup(driver):
    display = _x11_display_pointer(driver)
    if display is not None:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XSync.restype = ctypes.c_int
        x11.XSynchronize.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XSynchronize.restype = ctypes.c_void_p
        x11.XSync(display, 0)
        x11.XSynchronize(display, 0)


def _create_render_window(display_connection, width, height):
    """Create the platform window backing an otherwise offscreen render.

    The CadQuery OCP wheels use GLX on Linux.  GLX requires a real X11
    drawable even when the final image is read from a framebuffer, so a
    size-only ``Aspect_NeutralWindow`` leaves OCCT querying window handle 0.
    Keep the X11 window virtual so it is never mapped on the user's desktop.
    """
    if sys.platform.startswith("linux"):
        from OCP.Xw import Xw_Window

        window = Xw_Window(
            display_connection,
            "agentcad-render",
            0,
            0,
            width,
            height,
        )
        window.SetVirtual(True)
        return window

    window = Aspect_NeutralWindow()
    window.SetSize(width, height)
    return window


@_guard_linux_graphics_setup
def _setup_render(
    shape,
    width=800,
    height=600,
    parts=None,
    msaa=0,
    background_color=None,
    show_edges=False,
    validation_markers=None,
    highlight_shape=None,
    depth_prepass=False,
):
    """Set up offscreen rendering pipeline, returning (view, context)."""
    sync_for_setup = sys.platform.startswith("linux") and not (
        "CSF_GraphicSync" in os.environ or "CALL_SYNCHRO_X" in os.environ
    )
    try:
        display_connection = Aspect_DisplayConnection()
        driver = _create_graphics_driver(display_connection, sync_for_setup)
    except Exception as exc:
        if sys.platform.startswith("linux"):
            raise _linux_render_unavailable_error(exc) from exc
        raise
    driver.ChangeOptions().contextNoAccel = True
    driver.ChangeOptions().buffersNoSwap = True

    viewer = V3d_Viewer(driver)
    ambient = V3d_AmbientLight(Quantity_Color(0.5, 0.5, 0.5, Quantity_TOC_RGB))
    viewer.AddLight(ambient)
    viewer.SetLightOn(ambient)
    key_light = V3d_DirectionalLight(
        gp_Dir(1, -1, -1),
        Quantity_Color(0.8, 0.8, 0.8, Quantity_TOC_RGB),
    )
    viewer.AddLight(key_light)
    viewer.SetLightOn(key_light)
    fill_light = V3d_DirectionalLight(
        gp_Dir(-1, 1, 0.5),
        Quantity_Color(0.4, 0.4, 0.4, Quantity_TOC_RGB),
    )
    viewer.AddLight(fill_light)
    viewer.SetLightOn(fill_light)
    underside_light = V3d_DirectionalLight(
        gp_Dir(0, 0, 1),
        Quantity_Color(0.25, 0.25, 0.25, Quantity_TOC_RGB),
    )
    viewer.AddLight(underside_light)
    viewer.SetLightOn(underside_light)

    view = viewer.CreateView()
    view.ChangeRenderingParams().NbMsaaSamples = msaa
    view.ChangeRenderingParams().ToEnableDepthPrepass = depth_prepass
    if background_color is not None:
        view.SetBackgroundColor(
            Quantity_Color(*background_color, Quantity_TOC_RGB)
        )
    try:
        window = _create_render_window(display_connection, width, height)
        view.SetWindow(window)
    except Exception as exc:
        if sys.platform.startswith("linux"):
            raise _linux_render_unavailable_error(exc) from exc
        raise

    context = AIS_InteractiveContext(viewer)

    part_items = []
    for idx, part in enumerate(parts or []):
        part_shape = part.get("topo_shape")
        if part_shape is None:
            continue
        part_items.append((
            part_shape,
            _parse_color(part.get("color")),
            idx,
            part.get("material"),
        ))

    if part_items:
        for part_shape, parsed_color, idx, material in part_items:
            ais_shape = AIS_Shape(part_shape)
            material_name = (
                Graphic3d_NameOfMaterial_Plastered
                if material == "matte"
                else Graphic3d_NameOfMaterial_Silver
            )
            ais_shape.SetMaterial(Graphic3d_MaterialAspect(material_name))
            ais_shape.Attributes().SetFaceBoundaryDraw(show_edges)
            r, g, b = parsed_color or _GLB_PALETTE[idx % len(_GLB_PALETTE)]
            ais_shape.SetColor(Quantity_Color(r, g, b, Quantity_TOC_RGB))
            context.Display(ais_shape, 1, -1, False)
        context.UpdateCurrentViewer()
    else:
        ais_shape = AIS_Shape(shape)
        ais_shape.SetMaterial(Graphic3d_MaterialAspect(Graphic3d_NameOfMaterial_Silver))
        ais_shape.Attributes().SetFaceBoundaryDraw(show_edges)
        if highlight_shape is not None:
            ais_shape.SetTransparency(0.75)
        context.Display(ais_shape, 1, -1, True)

    if highlight_shape is not None:
        from OCP.Graphic3d import Graphic3d_ZLayerId_Topmost
        from OCP.TopAbs import TopAbs_EDGE

        overlay = AIS_Shape(highlight_shape)
        overlay.SetColor(Quantity_Color(1.0, 0.45, 0.02, Quantity_TOC_RGB))
        overlay.SetWidth(5)
        overlay.Attributes().SetFaceBoundaryDraw(True)
        overlay.SetZLayer(Graphic3d_ZLayerId_Topmost)
        context.Display(overlay, 0 if highlight_shape.ShapeType() == TopAbs_EDGE else 1, -1, False)
        context.UpdateCurrentViewer()

    if validation_markers:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
        from OCP.gp import gp_Pnt
        from OCP.Graphic3d import Graphic3d_ZLayerId_Topmost
        from agentcad.validation import deflection_for_shape
        radius = max(deflection_for_shape(shape) * 3, 0.05)
        for marker in validation_markers:
            points = [gp_Pnt(p['x'], p['y'], p['z']) for p in marker['points']]
            items = []
            if len(points) == 1:
                items.append(BRepPrimAPI_MakeSphere(points[0], radius).Shape())
            else:
                for a, b in zip(points, points[1:]):
                    if a.Distance(b) > 1e-7:
                        items.append(BRepBuilderAPI_MakeEdge(a, b).Shape())
            for item in items:
                overlay = AIS_Shape(item)
                overlay.SetColor(Quantity_Color(1, 0.05, 0.03, Quantity_TOC_RGB))
                overlay.SetWidth(4)
                overlay.SetZLayer(Graphic3d_ZLayerId_Topmost)
                context.Display(overlay, 1 if len(points) == 1 else 0, -1, False)
        context.UpdateCurrentViewer()
    if sync_for_setup:
        _finish_synchronous_setup(driver)
    return view, context


def _capture(view, output_path, width=800, height=600, msaa=0):
    """Capture the current view to a PNG file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Some offscreen/software-GL drivers accept NbMsaaSamples but do not apply
    # it to V3d_View.ToPixMap(). Always render nonzero-MSAA requests at 2x
    # resolution and downsample so antialiasing is effective on those drivers.
    capture_scale = 2 if msaa else 1
    pixmap = Image_AlienPixMap()
    if not view.ToPixMap(pixmap, width * capture_scale, height * capture_scale):
        raise RenderCaptureError(f"Could not read pixels for {output_path.name}.")
    if not pixmap.Save(TCollection_AsciiString(str(output_path))):
        raise RenderCaptureError(f"Could not save PNG to {output_path}.")
    if capture_scale > 1:
        from PIL import Image

        with Image.open(output_path) as image:
            resized = image.resize((width, height), Image.Resampling.LANCZOS)
            resized.save(output_path)


def _apply_camera(view, zoom, focus, fit):
    """Apply focus, fit, and zoom to a view."""
    if focus:
        view.SetAt(focus[0], focus[1], focus[2])
    if fit:
        view.FitAll()
    if zoom != 1.0:
        view.SetZoom(zoom)
    view.Redraw()


def _isolate_linux_render(render):
    signature = inspect.signature(render)

    @wraps(render)
    def isolated(*args, **kwargs):
        if not _ISOLATE_NATIVE_RENDER:
            return render(*args, **kwargs)
        from agentcad.render_worker import render_in_worker

        arguments = dict(signature.bind(*args, **kwargs).arguments)
        for name in ("view_specs", "output_paths"):
            if name in arguments:
                arguments[name] = list(arguments[name])
        return render_in_worker(render.__name__, arguments)

    return isolated


@_isolate_linux_render
def render_shape(shape, view_name, output_path, width=800, height=600,
                 zoom=1.0, focus=None, fit=True, parts=None, msaa=0, validation_markers=None):
    """Render a TopoDS_Shape to a PNG file from the given view."""
    orientation = VIEWS[view_name]
    extra = {"validation_markers": validation_markers} if validation_markers is not None else {}
    view, _ctx = _setup_render(shape, width, height, parts=parts, msaa=msaa, **extra)

    view.SetProj(orientation)
    _apply_camera(view, zoom, focus, fit)

    _capture(view, output_path, width, height, msaa=msaa)


@_isolate_linux_render
def render_shape_batch(
    shape,
    view_specs,
    output_paths,
    width=512,
    height=512,
    parts=None,
    msaa=0,
    background_color=None,
    show_edges=False,
):
    """Render multiple views of the same shape through ONE viewer setup.

    Shares the OpenGL context, lights, and AIS geometry upload across all views —
    much faster than N sequential render_shape() calls that each build fresh
    setup from scratch.

    Args:
        shape: TopoDS_Shape to render.
        view_specs: Iterable of either named views ("front", "iso", ...) or
            custom (azimuth, elevation) tuples in degrees.
        output_paths: Parallel iterable of output PNG paths.
        width, height: Per-view dimensions in pixels.
        msaa: Number of multisample antialiasing samples; 0 disables MSAA.
        show_edges: Draw visible face boundaries for CAD-readable previews.
    """
    view, _ctx = _setup_render(
        shape,
        width,
        height,
        parts=parts,
        msaa=msaa,
        background_color=background_color,
        show_edges=show_edges,
    )
    for spec, out_path in zip(view_specs, output_paths):
        if isinstance(spec, str):
            view.SetProj(VIEWS[spec])
        else:
            az, el = spec
            az_r = math.radians(az)
            el_r = math.radians(el)
            vx = -math.sin(az_r) * math.cos(el_r)
            vy = math.cos(az_r) * math.cos(el_r)
            vz = -math.sin(el_r)
            view.SetProj(vx, vy, vz)
            view.SetUp(0, 0, 1)
        view.FitAll()
        view.Redraw()
        _capture(view, out_path, width, height, msaa=msaa)


@_isolate_linux_render
def _render_part_previews(jobs):
    """Render a build's per-part PNGs with one worker startup."""
    for shape, path, part in jobs:
        render_shape.__wrapped__(shape, "iso", path, parts=[part])


# The default composite balances plan and underside coverage with two
# three-dimensional views. Keeping this as the single camera definition means
# previews and every comparison artifact show the same evidence.
_COMPOSITE_VIEWS = [
    ("TOP", "top"),
    ("BOTTOM", "bottom"),
    ("UPPER ISO", (45, -25)),
    ("LOWER ISO", (45, 25)),
]


@dataclass(frozen=True)
class ComparisonSourceViews:
    """The four rendered source panels shared by comparison artifacts."""

    per_view_size: int
    reference: tuple
    candidate: tuple
    reference_masks: tuple
    candidate_masks: tuple


_COMPARISON_MASK_BACKGROUND = (1.0, 0.0, 1.0)
_COMPARISON_MASK_BACKGROUND_RGB = (255, 0, 255)
_DISPLAY_BACKGROUND_RGB = (77, 77, 77)


def _comparison_source_image(image):
    """Return the display panel and color-independent silhouette mask."""
    from PIL import Image

    mask = _object_mask(
        image,
        background=_COMPARISON_MASK_BACKGROUND_RGB,
    )
    display = Image.new("RGB", image.size, _DISPLAY_BACKGROUND_RGB)
    display.paste(image, mask=mask)
    return display, mask


def render_comparison_source_views(
    shape_a,
    shape_b,
    *,
    per_view_size,
    parts_a=None,
    parts_b=None,
):
    """Render each source/view combination once and keep the pixels in memory."""
    import tempfile
    from PIL import Image

    specs = [view[1] for view in _COMPOSITE_VIEWS]
    with tempfile.TemporaryDirectory() as tmp:
        a_paths = [Path(tmp) / f"a_{i}.png" for i in range(len(specs))]
        b_paths = [Path(tmp) / f"b_{i}.png" for i in range(len(specs))]
        render_shape_batch(
            shape_a,
            specs,
            a_paths,
            width=per_view_size,
            height=per_view_size,
            parts=parts_a,
            background_color=_COMPARISON_MASK_BACKGROUND,
            show_edges=True,
        )
        render_shape_batch(
            shape_b,
            specs,
            b_paths,
            width=per_view_size,
            height=per_view_size,
            parts=parts_b,
            background_color=_COMPARISON_MASK_BACKGROUND,
            show_edges=True,
        )
        reference_pairs = tuple(
            _comparison_source_image(Image.open(path).convert("RGB"))
            for path in a_paths
        )
        candidate_pairs = tuple(
            _comparison_source_image(Image.open(path).convert("RGB"))
            for path in b_paths
        )

    return ComparisonSourceViews(
        per_view_size=per_view_size,
        reference=tuple(pair[0] for pair in reference_pairs),
        candidate=tuple(pair[0] for pair in candidate_pairs),
        reference_masks=tuple(pair[1] for pair in reference_pairs),
        candidate_masks=tuple(pair[1] for pair in candidate_pairs),
    )


def _image_label_font(size):
    from PIL import ImageFont

    try:
        return ImageFont.truetype("DejaVuSans.ttf", size=size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


@_isolate_linux_render
def render_geometry_sheet(shape, output_path, *, annotations, dimensions, title, target=None):
    """1024-square inspection sheet: assembly-frame iso/top/front/right.

    Leader endpoints come from the exact same camera that captured each
    panel. Highlighted geometry is intentionally shown through the context.
    Returns pixel and model coordinates for auditable ID/image correspondence.
    """
    import tempfile
    from PIL import Image, ImageDraw

    width, height, header, label_height = 512, 452, 88, 24
    render_height = height - label_height
    output = Image.new("RGB", (1024, 1024), (245, 245, 245))
    draw = ImageDraw.Draw(output)
    font = _image_label_font(15)
    draw.text((16, 10), title, fill=(25, 25, 25), font=_image_label_font(21))
    draw.text((16, 40), "X {:.6g}  Y {:.6g}  Z {:.6g} mm | assembly coordinates".format(
        dimensions["x"], dimensions["y"], dimensions["z"],
    ), fill=(25, 25, 25), font=font)
    draw.text((16, 64), "ORANGE: target shown through model" if target is not None else "ID leaders point to target geometry; labels are a sample for overall views",
              fill=(25, 25, 25), font=font)
    view, context = _setup_render(
        shape, width, render_height, background_color=(0.9, 0.91, 0.93),
        show_edges=True, highlight_shape=target, depth_prepass=True,
    )
    projections = []
    try:
        with tempfile.TemporaryDirectory() as temp:
            for i, name in enumerate(("iso", "top", "front", "right")):
                view.SetProj(VIEWS[name])
                view.FitAll(0.18)
                view.Redraw()
                path = Path(temp) / f"{name}.png"
                _capture(view, path, width, render_height)
                x0, y0 = (i % 2) * width, header + (i // 2) * height
                draw.text((x0 + 12, y0 + 3), name.upper(), fill=(25, 25, 25), font=font)
                with Image.open(path) as panel:
                    output.paste(panel.convert("RGB"), (x0, y0 + label_height))
                for j, annotation in enumerate(annotations):
                    px, py = view.Convert(*map(float, annotation["point"]))
                    endpoint = [x0 + px, y0 + label_height + py]
                    label = annotation["id"]
                    text_width = draw.textbbox((0, 0), label, font=font)[2] + 10
                    right = px >= width / 2
                    lx = x0 + width - text_width - 6 if right else x0 + 6
                    ly = y0 + label_height + 8 + j * 25
                    start = [lx if right else lx + text_width, ly + 10]
                    draw.line([tuple(start), tuple(endpoint)], fill=(150, 65, 0), width=2)
                    draw.ellipse((endpoint[0] - 3, endpoint[1] - 3, endpoint[0] + 3, endpoint[1] + 3), fill=(230, 95, 0))
                    draw.rectangle((lx, ly, lx + text_width, ly + 21), fill=(255, 255, 255), outline=(150, 65, 0))
                    draw.text((lx + 4, ly + 2), label, font=font, fill=(70, 35, 0))
                    projections.append({"id": label, "view": name, "point": annotation["point"],
                                        "pixel": endpoint, "label_box": [lx, ly, lx + text_width, ly + 21]})
                draw.line([(x0, y0), (x0, y0 + height)], fill=(180, 180, 180))
        draw.text((16, 999), "Next: agentcad inspect FILE --id ID --image | Inventory: geometry_manifest.json",
                  font=_image_label_font(13), fill=(25, 25, 25))
        output.save(output_path)
    finally:
        context.RemoveAll(False)
        view.Remove()
    return projections


def _projected_shape_extent(shape, view_spec):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    xmin, ymin, zmin, xmax, ymax, zmax = bbox.Get()
    dimensions = (xmax - xmin, ymax - ymin, zmax - zmin)

    if view_spec in {"top", "bottom"}:
        return max(dimensions[0], dimensions[1])

    azimuth, elevation = view_spec
    az_r = math.radians(azimuth)
    el_r = math.radians(elevation)
    direction = (
        -math.sin(az_r) * math.cos(el_r),
        math.cos(az_r) * math.cos(el_r),
        -math.sin(el_r),
    )
    right = (direction[1], -direction[0], 0.0)
    right_length = math.hypot(right[0], right[1])
    right = (right[0] / right_length, right[1] / right_length, 0.0)
    up = (
        right[1] * direction[2],
        -right[0] * direction[2],
        right[0] * direction[1] - right[1] * direction[0],
    )

    half = tuple(value / 2 for value in dimensions)
    corners = [
        (x, y, z)
        for x in (-half[0], half[0])
        for y in (-half[1], half[1])
        for z in (-half[2], half[2])
    ]
    horizontal = [sum(point[i] * right[i] for i in range(3)) for point in corners]
    vertical = [sum(point[i] * up[i] for i in range(3)) for point in corners]
    return max(max(horizontal) - min(horizontal), max(vertical) - min(vertical))


def _comparison_frame_scales(shape_a, shape_b, view_spec):
    extent_a = _projected_shape_extent(shape_a, view_spec)
    extent_b = _projected_shape_extent(shape_b, view_spec)
    common_extent = max(extent_a, extent_b)
    if common_extent <= 0:
        return 1.0, 1.0
    return extent_a / common_extent, extent_b / common_extent


def _scale_image_about_center(image, scale, background=None):
    from PIL import Image

    if scale >= 0.999:
        return image
    scaled_size = (
        max(1, round(image.width * scale)),
        max(1, round(image.height * scale)),
    )
    resized = image.resize(scaled_size, Image.Resampling.LANCZOS)
    fill = image.getpixel((0, 0)) if background is None else background
    framed = Image.new(image.mode, image.size, fill)
    framed.paste(
        resized,
        ((image.width - resized.width) // 2, (image.height - resized.height) // 2),
    )
    return framed


def _object_mask(image, threshold=8, background=None):
    from PIL import Image, ImageChops

    if background is None:
        corners = [
            image.getpixel((0, 0)),
            image.getpixel((image.width - 1, 0)),
            image.getpixel((0, image.height - 1)),
            image.getpixel((image.width - 1, image.height - 1)),
        ]
        background = tuple(
            round(sum(pixel[channel] for pixel in corners) / len(corners))
            for channel in range(3)
        )
    difference = ImageChops.difference(
        image, Image.new("RGB", image.size, background)
    ).convert("L")
    return difference.point(lambda value: 255 if value > threshold else 0)


def _edge_mask(image, object_mask):
    from PIL import ImageChops, ImageFilter

    boundary = ImageChops.subtract(
        object_mask.filter(ImageFilter.MaxFilter(5)),
        object_mask.filter(ImageFilter.MinFilter(5)),
    )
    gradients = (
        image.convert("L")
        .filter(ImageFilter.GaussianBlur(radius=0.6))
        .filter(ImageFilter.FIND_EDGES)
        .point(lambda value: 255 if value > 18 else 0)
    )
    surface_edges = ImageChops.multiply(
        gradients, object_mask.filter(ImageFilter.MaxFilter(3))
    )
    return ImageChops.lighter(boundary, surface_edges)


def _mask_pixel_count(mask):
    return mask.histogram()[255]


def _semantic_diff_panel(image_a, image_b, mask_a=None, mask_b=None):
    from PIL import Image, ImageChops

    if mask_a is None:
        mask_a = _object_mask(image_a)
    if mask_b is None:
        mask_b = _object_mask(image_b)
    shared = ImageChops.multiply(mask_a, mask_b)
    removed = ImageChops.subtract(mask_a, mask_b)
    added = ImageChops.subtract(mask_b, mask_a)
    union = ImageChops.lighter(mask_a, mask_b)

    edge_a = _edge_mask(image_a, mask_a)
    edge_b = _edge_mask(image_b, mask_b)
    shared_edges = ImageChops.multiply(edge_a, edge_b)
    removed_edges = ImageChops.subtract(edge_a, edge_b)
    added_edges = ImageChops.subtract(edge_b, edge_a)

    panel = Image.new("RGB", image_a.size, (255, 255, 255))
    panel.paste((210, 214, 220), mask=shared)
    panel.paste((0, 114, 178), mask=removed)
    panel.paste((230, 159, 0), mask=added)
    panel.paste((0, 62, 105), mask=removed_edges)
    panel.paste((145, 82, 0), mask=added_edges)
    panel.paste((55, 65, 81), mask=shared_edges)

    union_pixels = _mask_pixel_count(union)
    shared_pixels = _mask_pixel_count(shared)
    removed_pixels = _mask_pixel_count(removed)
    added_pixels = _mask_pixel_count(added)
    denominator = union_pixels or 1
    return panel, {
        "coincident_fraction_of_union": round(
            shared_pixels / denominator,
            4,
        ),
        "reference_only_fraction_of_union": round(
            removed_pixels / denominator,
            4,
        ),
        "candidate_only_fraction_of_union": round(
            added_pixels / denominator,
            4,
        ),
        "_shared_pixels": shared_pixels,
        "_union_pixels": union_pixels,
    }


def _overlap_classification(ratio):
    if ratio >= 0.8:
        return "high"
    if ratio >= 0.5:
        return "moderate"
    return "low"


def _compose_4view(images, per_view_size):
    """Compose already-rendered source panels using the default 2x2 layout."""
    from PIL import Image, ImageDraw

    labels = [v[0] for v in _COMPOSITE_VIEWS]
    w, h = per_view_size, per_view_size
    label_h = 30
    label_font = _image_label_font(18)
    composite = Image.new("RGB", (w * 2, (h + label_h) * 2), (245, 245, 245))

    positions = [(0, 0), (w, 0), (0, h + label_h), (w, h + label_h)]
    for image, (x, y) in zip(images, positions):
        composite.paste(image, (x, y + label_h))

    draw = ImageDraw.Draw(composite)
    for (x, y), label in zip(positions, labels):
        draw.text((x + 10, y + 4), label, fill=(40, 40, 40), font=label_font)
    draw.line(
        [(w, 0), (w, (h + label_h) * 2)],
        fill=(200, 200, 200),
        width=1,
    )
    draw.line(
        [(0, h + label_h), (w * 2, h + label_h)],
        fill=(200, 200, 200),
        width=1,
    )
    return composite


def render_composite_4view(
    shape,
    output_path,
    per_view_size=512,
    parts=None,
    *,
    show_edges=True,
):
    """Render a balanced top, bottom, upper-iso, and lower-iso composite.

    This is the default preview agents get after every successful run. One
    shape → four informative angles → single image.
    """
    import tempfile
    from PIL import Image

    specs = [v[1] for v in _COMPOSITE_VIEWS]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_paths = [Path(tmp) / f"panel_{i}.png" for i in range(len(specs))]
        render_shape_batch(
            shape,
            specs,
            tmp_paths,
            width=per_view_size,
            height=per_view_size,
            parts=parts,
            show_edges=show_edges,
        )
        images = [Image.open(path).convert("RGB") for path in tmp_paths]
        _compose_4view(images, per_view_size).save(str(output_path))


def render_solid_comparison(
    shape,
    parts,
    output_path,
    per_view_size=512,
    comparison_data=None,
):
    """Render actual shared/reference-only/candidate-only 3D volumes."""
    import tempfile
    from PIL import Image, ImageDraw

    legend_h = 132
    legend_font = _image_label_font(18)
    with tempfile.TemporaryDirectory() as tmp:
        composite_path = Path(tmp) / "solid_comparison.png"
        render_composite_4view(
            shape,
            composite_path,
            per_view_size=per_view_size,
            parts=parts,
            show_edges=False,
        )
        with Image.open(composite_path) as source:
            source = source.convert("RGB")
            output = Image.new(
                "RGB",
                (source.width, source.height + legend_h),
                (245, 245, 245),
            )
            output.paste(source, (0, legend_h))

        draw = ImageDraw.Draw(output)
        approximate = (comparison_data or {}).get("accuracy") == "approximate"
        title = (
            "APPROXIMATE VOXEL 3D VOLUME | NO ALIGNMENT APPLIED"
            if approximate
            else "SOURCE-FRAME 3D VOLUME | NO ALIGNMENT APPLIED"
        )
        draw.text(
            (10, 8),
            title,
            fill=(40, 40, 40),
            font=legend_font,
        )
        volumes = (comparison_data or {}).get("volumes", {})
        unit = (comparison_data or {}).get("units", {}).get("volume")

        def _legend_text(label, key):
            if key not in volumes or not unit:
                return label
            if approximate:
                label = label.replace(" 3D VOLUME", "")
                return f"APPROX. {label} | {volumes[key]:,.2f} {unit}"
            return f"{label} | {volumes[key]:,.4f} {unit}"

        legend = (
            (
                (210, 214, 220),
                _legend_text("SHARED 3D VOLUME", "shared"),
            ),
            (
                (0, 114, 178),
                _legend_text("REFERENCE-ONLY 3D VOLUME", "reference_only"),
            ),
            (
                (230, 159, 0),
                _legend_text("CANDIDATE-ONLY 3D VOLUME", "candidate_only"),
            ),
        )
        for index, (color, label) in enumerate(legend):
            y = 40 + index * 30
            draw.rectangle([(10, y + 1), (29, y + 20)], fill=color)
            draw.text((38, y), label, fill=(40, 40, 40), font=legend_font)

        output.save(str(output_path))


def render_diff_overlay(shape_a, shape_b, label_a, label_b, output_path,
                        width=1024, height=1024, view_name="iso",
                        parts_a=None, parts_b=None, source_views=None):
    """Render four center-aligned semantic difference maps.

    Coincident projection is gray, A-only projected pixels are blue, and
    B-only projected pixels are orange. The return value describes the same
    masks used to make the image.
    """
    from PIL import Image, ImageDraw

    del view_name  # Diff artifacts always use the standard four comparison views.
    labels = [view[0] for view in _COMPOSITE_VIEWS]
    specs = [view[1] for view in _COMPOSITE_VIEWS]
    per_view_size = max(64, min(width, height) // 2)
    label_h = 34
    legend_h = 108
    label_font = _image_label_font(18)
    legend_font = _image_label_font(18)

    if source_views is None:
        source_views = render_comparison_source_views(
            shape_a,
            shape_b,
            per_view_size=per_view_size,
            parts_a=parts_a,
            parts_b=parts_b,
        )
    if source_views.per_view_size != per_view_size:
        raise ValueError(
            "Shared comparison source views do not match the requested size."
        )

    a_paths = source_views.reference
    b_paths = source_views.candidate
    a_masks = source_views.reference_masks
    b_masks = source_views.candidate_masks
    panels = []
    view_stats = []
    for label, a_path, b_path, a_mask, b_mask, spec in zip(
        labels,
        a_paths,
        b_paths,
        a_masks,
        b_masks,
        specs,
    ):
        a_img = a_path.copy()
        b_img = b_path.copy()
        scale_a, scale_b = _comparison_frame_scales(shape_a, shape_b, spec)
        a_img = _scale_image_about_center(a_img, scale_a)
        b_img = _scale_image_about_center(b_img, scale_b)
        a_mask = _scale_image_about_center(
            a_mask, scale_a, background=0
        ).point(lambda value: 255 if value > 127 else 0)
        b_mask = _scale_image_about_center(
            b_mask, scale_b, background=0
        ).point(lambda value: 255 if value > 127 else 0)
        panel, stats = _semantic_diff_panel(
            a_img,
            b_img,
            mask_a=a_mask,
            mask_b=b_mask,
        )
        panels.append(panel)
        view_stats.append({
            "view": label.lower().replace(" ", "_").replace("-", "_"),
            **stats,
        })

    panel_stride = per_view_size + label_h
    composite = Image.new(
        "RGB",
        (per_view_size * 2, legend_h + panel_stride * 2),
        (245, 245, 245),
    )
    positions = [
        (0, legend_h),
        (per_view_size, legend_h),
        (0, legend_h + panel_stride),
        (per_view_size, legend_h + panel_stride),
    ]
    for panel, (x, y) in zip(panels, positions):
        composite.paste(panel, (x, y + label_h))

    draw = ImageDraw.Draw(composite)
    draw.rectangle([(10, 9), (29, 28)], fill=(210, 214, 220))
    draw.text(
        (38, 8),
        "COINCIDENT PROJECTED PIXELS",
        fill=(40, 40, 40),
        font=legend_font,
    )
    draw.rectangle([(10, 41), (29, 60)], fill=(0, 114, 178))
    draw.text(
        (38, 40),
        f"REFERENCE-ONLY PROJECTION | A (previous) | {label_a}",
        fill=(40, 40, 40),
        font=legend_font,
    )
    draw.rectangle([(10, 73), (29, 92)], fill=(230, 159, 0))
    draw.text(
        (38, 72),
        f"CANDIDATE-ONLY PROJECTION | B (current) | {label_b}",
        fill=(40, 40, 40),
        font=legend_font,
    )
    for (x, y), label, stats in zip(positions, labels, view_stats):
        overlap = round(stats["coincident_fraction_of_union"] * 100)
        draw.text(
            (x + 10, y + 5),
            f"{label} | SILHOUETTE OVERLAP {overlap}%",
            fill=(40, 40, 40),
            font=label_font,
        )
    divider_x = per_view_size
    divider_y = legend_h + panel_stride
    draw.line(
        [(divider_x, legend_h), (divider_x, composite.height)],
        fill=(200, 200, 200),
        width=1,
    )
    draw.line(
        [(0, divider_y), (composite.width, divider_y)],
        fill=(200, 200, 200),
        width=1,
    )
    composite.save(str(output_path))

    shared_pixels = sum(stats.pop("_shared_pixels") for stats in view_stats)
    union_pixels = sum(stats.pop("_union_pixels") for stats in view_stats)
    overlap_ratio = round(shared_pixels / (union_pixels or 1), 4)
    return {
        "method": "four_view_image_mask",
        "scope": "2d_projected_pixels",
        "alignment": {
            "mode": "bounding_box_center",
            "rotation": "preserved",
            "relative_scale": "preserved",
        },
        "score": {
            "metric": "projection_intersection_over_union",
            "value": overlap_ratio,
            "classification": _overlap_classification(overlap_ratio),
            "aggregation": "foreground_union_pixel_weighted_across_views",
        },
        "meaning": (
            "Visual silhouette overlap across four rendered viewpoints; "
            "not shared physical volume or model correctness."
        ),
        "limitations": [
            "Does not establish shared 3D geometry.",
            "Does not identify physical material additions or removals.",
        ],
        "views": view_stats,
    }


def render_diff_side_by_side(
    shape_a,
    shape_b,
    label_a,
    label_b,
    output_path,
    width=512,
    height=512,
    view_name="iso",
    parts_a=None,
    parts_b=None,
    source_views=None,
):
    """Render two composites and return source panels reusable by the overlay."""
    from PIL import Image, ImageDraw

    del view_name  # Diff artifacts always use the standard four comparison views.
    label_h = 36
    label_font = _image_label_font(20)
    per_view_size = max(64, min(width, height))
    if source_views is None:
        source_views = render_comparison_source_views(
            shape_a,
            shape_b,
            per_view_size=per_view_size,
            parts_a=parts_a,
            parts_b=parts_b,
        )
    if source_views.per_view_size != per_view_size:
        raise ValueError(
            "Shared comparison source views do not match the requested size."
        )

    a_img = _compose_4view(source_views.reference, per_view_size)
    b_img = _compose_4view(source_views.candidate, per_view_size)
    composite_w = a_img.width + b_img.width
    composite_h = max(a_img.height, b_img.height) + label_h
    composite = Image.new("RGB", (composite_w, composite_h), (245, 245, 245))
    composite.paste(a_img, (0, label_h))
    composite.paste(b_img, (a_img.width, label_h))

    draw = ImageDraw.Draw(composite)
    draw.text(
        (12, 5),
        f"A (previous) · {label_a}",
        fill=(40, 40, 40),
        font=label_font,
    )
    draw.text(
        (a_img.width + 12, 5),
        f"B (current) · {label_b}",
        fill=(40, 40, 40),
        font=label_font,
    )
    divider_x = a_img.width
    draw.line(
        [(divider_x, 0), (divider_x, composite_h)],
        fill=(180, 180, 180),
        width=1,
    )
    composite.save(str(output_path))
    return source_views


@_isolate_linux_render
def render_shape_custom(shape, azimuth, elevation, output_path,
                        width=800, height=600, zoom=1.0, focus=None, fit=True,
                        parts=None, msaa=0, validation_markers=None):
    """Render a TopoDS_Shape to a PNG file from a custom azimuth/elevation angle."""
    az = math.radians(azimuth)
    el = math.radians(elevation)

    vx = -math.sin(az) * math.cos(el)
    vy = math.cos(az) * math.cos(el)
    vz = -math.sin(el)

    extra = {"validation_markers": validation_markers} if validation_markers is not None else {}
    view, _ctx = _setup_render(shape, width, height, parts=parts, msaa=msaa, **extra)

    view.SetProj(vx, vy, vz)
    view.SetUp(0, 0, 1)
    _apply_camera(view, zoom, focus, fit)

    _capture(view, output_path, width, height, msaa=msaa)


def render_views(shape, view_names, output_dir):
    """Render multiple views of a shape, returning a dict of {view_name: path_str}."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    result = {}
    for name in view_names:
        out_path = output_dir / f"{name}.png"
        render_shape(shape, name, out_path)
        result[name] = str(out_path)
    return result
