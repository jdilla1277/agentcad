"""OCCT B-rep sectioning (cutaway) and saved-geometry cavity/hollowness evidence.

All measurements and classifications here are derived directly from saved
TopoDS_Shape B-rep geometry — never from script intent or design estimates.
"""
from __future__ import annotations

import math
from typing import Any


def _shape_bbox(shape) -> dict[str, list[float]]:
    """Return exact OCCT bounding box as {'x': [min, max], 'y': [...], 'z': [...]}."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, box, True, False)
    except Exception:
        BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        raise ValueError("Shape has an empty bounding box and cannot be sectioned.")
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    return {
        "x": [round(float(xmin), 6), round(float(xmax), 6)],
        "y": [round(float(ymin), 6), round(float(ymax), 6)],
        "z": [round(float(zmin), 6), round(float(zmax), 6)],
    }


def _solid_volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _surface_area(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass())


def _make_half_space_box(bbox: dict[str, list[float]], axis: str, offset_mm: float, flip: bool):
    """Build a generous bounding box covering the side to REMOVE.

    Convention (matching Three.js interactive Section plane):
      flip=False -> keeps coord <= offset_mm (removes coord > offset_mm)
      flip=True  -> keeps coord >= offset_mm (removes coord < offset_mm)
    """
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    span_x = bbox["x"][1] - bbox["x"][0]
    span_y = bbox["y"][1] - bbox["y"][0]
    span_z = bbox["z"][1] - bbox["z"][0]
    pad = max(max(span_x, span_y, span_z) * 2.0, 50.0)

    lo = [bbox["x"][0] - pad, bbox["y"][0] - pad, bbox["z"][0] - pad]
    hi = [bbox["x"][1] + pad, bbox["y"][1] + pad, bbox["z"][1] + pad]
    idx = {"x": 0, "y": 1, "z": 2}[axis]
    if flip:
        # Remove coord < offset_mm
        hi[idx] = offset_mm
        if lo[idx] >= hi[idx] - 1.0:
            lo[idx] = offset_mm - pad
    else:
        # Remove coord > offset_mm
        lo[idx] = offset_mm
        if hi[idx] <= lo[idx] + 1.0:
            hi[idx] = offset_mm + pad

    return BRepPrimAPI_MakeBox(
        gp_Pnt(lo[0], lo[1], lo[2]),
        gp_Pnt(hi[0], hi[1], hi[2]),
    ).Shape()


def _make_section_plane_face(bbox: dict[str, list[float]], axis: str, offset_mm: float):
    """Build a large planar TopoDS_Face lying on coord == offset_mm."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt

    cx = (bbox["x"][0] + bbox["x"][1]) / 2.0
    cy = (bbox["y"][0] + bbox["y"][1]) / 2.0
    cz = (bbox["z"][0] + bbox["z"][1]) / 2.0
    max_span = max(
        bbox["x"][1] - bbox["x"][0],
        bbox["y"][1] - bbox["y"][0],
        bbox["z"][1] - bbox["z"][0],
        10.0,
    )
    half = max_span * 2.0
    if axis == "x":
        pln = gp_Pln(gp_Ax3(gp_Pnt(offset_mm, cy, cz), gp_Dir(1, 0, 0)))
    elif axis == "y":
        pln = gp_Pln(gp_Ax3(gp_Pnt(cx, offset_mm, cz), gp_Dir(0, 1, 0)))
    else:
        pln = gp_Pln(gp_Ax3(gp_Pnt(cx, cy, offset_mm), gp_Dir(0, 0, 1)))
    return BRepBuilderAPI_MakeFace(pln, -half, half, -half, half).Face()


def _count_faces(shape) -> int:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    count = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        count += 1
        exp.Next()
    return count


def _count_wires(shape) -> int:
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer

    count = 0
    exp = TopExp_Explorer(shape, TopAbs_WIRE)
    while exp.More():
        count += 1
        exp.Next()
    return count


def _cut_single_shape(shape, half_box):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut

    cutter = BRepAlgoAPI_Cut(shape, half_box)
    cutter.Build()
    if not cutter.IsDone():
        cutter = BRepAlgoAPI_Cut(shape, half_box)
        cutter.SetFuzzyValue(1e-4)
        cutter.Build()
        if not cutter.IsDone():
            raise RuntimeError("OCCT BRepAlgoAPI_Cut failed to build section cutaway.")
    return cutter.Shape()


def _extract_section_cap_faces(shape, bbox: dict[str, list[float]], axis: str, offset_mm: float):
    """Compute the exact 2D planar cross-section faces where the plane cuts solid material."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common

    plane_face = _make_section_plane_face(bbox, axis, offset_mm)
    common = BRepAlgoAPI_Common(shape, plane_face)
    common.Build()
    if not common.IsDone():
        common = BRepAlgoAPI_Common(shape, plane_face)
        common.SetFuzzyValue(1e-4)
        common.Build()
    if not common.IsDone():
        return None
    cap = common.Shape()
    if _count_faces(cap) == 0:
        return None
    return cap


def cut_shape_by_section(
    shape,
    *,
    axis: str,
    offset_mm: float | None = None,
    flip: bool = False,
    parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Slice a TopoDS_Shape (and optional parts list) with an OCCT B-rep half-space cut.

    Does not mutate the input shape or saved STEP file.

    Returns a dict with:
      - ``shape``: resulting cutaway TopoDS_Shape
      - ``cap_shape``: planar cross-section cap TopoDS_Shape (or None if plane misses solids)
      - ``parts``: cut copy of ``parts`` list when provided (preserving colors/materials)
      - ``metadata``: JSON-serializable section summary
    """
    axis_l = axis.lower()
    if axis_l not in ("x", "y", "z"):
        raise ValueError(f"Invalid section axis '{axis}'. Expected 'x', 'y', or 'z'.")

    bbox = _shape_bbox(shape)
    lo, hi = bbox[axis_l]
    resolved_offset = round((lo + hi) / 2.0, 6) if offset_mm is None else float(offset_mm)
    if not math.isfinite(resolved_offset):
        raise ValueError("Section offset_mm must be a finite number.")

    intersects_bbox = (lo + 1e-6) < resolved_offset < (hi - 1e-6)
    kept_op = ">=" if flip else "<="
    kept_side = f"{axis_l.upper()} {kept_op} {resolved_offset:g} mm"

    # Handle planes strictly outside the model cleanly without emptying or failing.
    if (not flip and resolved_offset >= hi) or (flip and resolved_offset <= lo):
        return {
            "shape": shape,
            "cap_shape": None,
            "parts": parts,
            "metadata": {
                "axis": axis_l,
                "offset_mm": round(resolved_offset, 6),
                "flip": bool(flip),
                "kept_side": kept_side,
                "intersects_bbox": False,
                "cut_face_count": 0,
                "cut_wire_count": 0,
                "cut_area_mm2": 0.0,
                "empty_result": False,
                "original_bbox_mm": bbox,
                "note": "Section plane lies outside the model on the kept side; full model remains visible.",
            },
        }

    if (not flip and resolved_offset <= lo) or (flip and resolved_offset >= hi):
        raise ValueError(
            f"Section plane {kept_side} removes the entire model "
            f"(model {axis_l.upper()} spans [{lo:g}, {hi:g}] mm). "
            f"Choose an offset strictly between {lo:g} and {hi:g} mm, or flip the section side."
        )

    half_box = _make_half_space_box(bbox, axis_l, resolved_offset, flip)
    cut_shape = _cut_single_shape(shape, half_box)
    cap_shape = _extract_section_cap_faces(shape, bbox, axis_l, resolved_offset)

    cut_parts = None
    if parts:
        cut_parts = []
        for part in parts:
            part_shape = part.get("topo_shape")
            if part_shape is None:
                continue
            try:
                part_cut = _cut_single_shape(part_shape, half_box)
            except Exception:
                part_cut = None
            if part_cut is not None and _count_faces(part_cut) > 0:
                cut_parts.append({**part, "topo_shape": part_cut})

    cut_face_count = _count_faces(cap_shape) if cap_shape is not None else 0
    cut_wire_count = _count_wires(cap_shape) if cap_shape is not None else 0
    cut_area = round(_surface_area(cap_shape), 4) if cap_shape is not None else 0.0

    return {
        "shape": cut_shape,
        "cap_shape": cap_shape,
        "parts": cut_parts,
        "metadata": {
            "axis": axis_l,
            "offset_mm": round(resolved_offset, 6),
            "flip": bool(flip),
            "kept_side": kept_side,
            "intersects_bbox": intersects_bbox,
            "cut_face_count": cut_face_count,
            "cut_wire_count": cut_wire_count,
            "cut_area_mm2": cut_area,
            "empty_result": _count_faces(cut_shape) == 0,
            "original_bbox_mm": bbox,
        },
    }


def _extract_solids(shape) -> list:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    solids = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solids.append(TopoDS.Solid_s(exp.Current()))
        exp.Next()
    return solids


def _solid_shells_info(solid) -> dict[str, Any]:
    """Inspect a solid's outer shell and any sealed internal void shells."""
    from OCP.BRepClass3d import BRepClass3d
    from OCP.ShapeAnalysis import ShapeAnalysis_Shell
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    outer = None
    try:
        outer = BRepClass3d.OuterShell_s(solid)
    except Exception:
        outer = None

    shells = []
    exp = TopExp_Explorer(solid, TopAbs_SHELL)
    while exp.More():
        shells.append(TopoDS.Shell_s(exp.Current()))
        exp.Next()

    inner_shells = []
    for sh in shells:
        if outer is not None and sh.IsSame(outer):
            continue
        inner_shells.append(sh)

    # Fallback if OuterShell_s didn't match any enumerated shell
    if outer is None and len(shells) > 1:
        # Largest bbox volume shell is outer
        def _bvol(s):
            bb = _shape_bbox(s)
            return (
                (bb["x"][1] - bb["x"][0])
                * (bb["y"][1] - bb["y"][0])
                * (bb["z"][1] - bb["z"][0])
            )
        shells_sorted = sorted(shells, key=_bvol, reverse=True)
        outer = shells_sorted[0]
        inner_shells = shells_sorted[1:]

    closed_inner_voids = []
    for ish in inner_shells:
        sa = ShapeAnalysis_Shell()
        sa.LoadShells(ish)
        sa.CheckOrientedShells(ish, True)
        ibbox = _shape_bbox(ish)
        closed_inner_voids.append({
            "closed": not sa.HasFreeEdges(),
            "bbox_mm": ibbox,
            "dimensions_mm": {
                a: round(ibbox[a][1] - ibbox[a][0], 4) for a in ("x", "y", "z")
            },
        })

    return {
        "shell_count": len(shells),
        "internal_void_shell_count": len(closed_inner_voids),
        "internal_voids": closed_inner_voids,
    }


def _point_in_any_solid(solids: list, x: float, y: float, z: float, tol: float = 1e-6) -> bool:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    pt = gp_Pnt(x, y, z)
    for solid in solids:
        clf = BRepClass3d_SolidClassifier(solid, pt, tol)
        if clf.State() == TopAbs_IN:
            return True
    return False


def _probe_ray_intervals(
    shape,
    solids: list,
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
    span_min: float,
    span_max: float,
) -> dict[str, Any]:
    """Cast an exact B-rep ray and classify solid vs air intervals along [span_min, span_max].

    Returns solid_intervals and air_intervals in coordinate values along the ray
    (assuming origin + w * direction gives the point at parameter w).
    """
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    ox, oy, oz = origin
    dx, dy, dz = direction
    intersector = IntCurvesFace_ShapeIntersector()
    intersector.Load(shape, 1e-6)
    line = gp_Lin(gp_Pnt(ox, oy, oz), gp_Dir(dx, dy, dz))
    pad = max((span_max - span_min) * 0.2, 2.0)
    intersector.Perform(line, span_min - pad, span_max + pad)

    raw_ws: list[float] = []
    if intersector.IsDone():
        for i in range(1, intersector.NbPnt() + 1):
            w = float(intersector.WParameter(i))
            if span_min - 1e-3 <= w <= span_max + 1e-3:
                raw_ws.append(max(span_min, min(span_max, w)))

    raw_ws.sort()
    dedup_ws: list[float] = []
    for w in raw_ws:
        if not dedup_ws or abs(w - dedup_ws[-1]) > 1e-3:
            dedup_ws.append(w)

    # Build partition points including span_min and span_max
    pts = [span_min]
    for w in dedup_ws:
        if w - pts[-1] > 1e-3:
            pts.append(w)
    if span_max - pts[-1] > 1e-3:
        pts.append(span_max)

    solid_intervals: list[list[float]] = []
    air_intervals: list[list[float]] = []
    for a, b in zip(pts, pts[1:]):
        if b - a <= 1e-3:
            continue
        mid = (a + b) / 2.0
        mx = ox + mid * dx
        my = oy + mid * dy
        mz = oz + mid * dz
        target = solid_intervals if _point_in_any_solid(solids, mx, my, mz) else air_intervals
        if target and abs(a - target[-1][1]) <= 2e-3:
            target[-1][1] = round(b, 4)
        else:
            target.append([round(a, 4), round(b, 4)])

    return {
        "hit_count": len(dedup_ws),
        "solid_intervals": solid_intervals,
        "air_intervals": air_intervals,
    }


def analyze_cavity_evidence(shape) -> dict[str, Any]:
    """Produce deterministic, saved-geometry cavity/hollowness evidence from a TopoDS_Shape.

    Distinguishes:
      - ``open_cavity``: open underside/recess into an empty cavity (no closing bottom face at probe)
      - ``sealed_internal_void``: closed internal void shell(s) inside solid (bottom face seals cavity)
      - ``solid_filled``: continuous solid with no internal void shells and no open underside cavity
      - ``open_surface_not_solid``: shape has 0 closed solids
      - ``indeterminate``: complex geometry where center/offset probes need explicit section inspection

    All reported dimensions carry provenance ``saved_brep_geometry`` and never
    rely on source script parameters or design intent.
    """
    solids = _extract_solids(shape)
    bbox = _shape_bbox(shape)
    dims = {a: round(bbox[a][1] - bbox[a][0], 4) for a in ("x", "y", "z")}
    cx = (bbox["x"][0] + bbox["x"][1]) / 2.0
    cy = (bbox["y"][0] + bbox["y"][1]) / 2.0
    cz = (bbox["z"][0] + bbox["z"][1]) / 2.0

    if not solids:
        return {
            "provenance": "saved_brep_geometry",
            "classification": "open_surface_not_solid",
            "summary": "Saved geometry contains 0 closed solids (surface or open shell only).",
            "solid_count": 0,
            "internal_void_shell_count": 0,
            "underside_closure": "unknown_non_solid",
            "measured_facts": {
                "bbox_mm": bbox,
                "dimensions_mm": dims,
            },
            "unverified_notes": [
                "No closed solid is present, so solid wall thickness and closed-bottom checks cannot be established."
            ],
            "next_inspection_steps": [
                "Inspect shell closure and free edges with `agentcad inspect <file> --summary`.",
                "Render underside and section views with `agentcad render <file> --view bottom,lower_iso`.",
            ],
        }

    total_shell_count = 0
    total_internal_voids = 0
    internal_voids: list[dict[str, Any]] = []
    for solid in solids:
        info = _solid_shells_info(solid)
        total_shell_count += info["shell_count"]
        total_internal_voids += info["internal_void_shell_count"]
        internal_voids.extend(info["internal_voids"])

    total_volume = round(_solid_volume(shape), 4)
    bbox_volume = round(dims["x"] * dims["y"] * dims["z"], 4)
    fill_ratio = round(total_volume / bbox_volume, 4) if bbox_volume > 1e-9 else None

    zmin, zmax = bbox["z"]
    xmin, xmax = bbox["x"]
    ymin, ymax = bbox["y"]

    # Primary +Z center probe through (cx, cy) from zmin to zmax
    center_z = _probe_ray_intervals(shape, solids, (cx, cy, 0.0), (0.0, 0.0, 1.0), zmin, zmax)
    z_solids = center_z["solid_intervals"]
    z_airs = center_z["air_intervals"]

    # Quarter-offset +Z probes to detect off-center cavities or partial bottom floors
    rx = dims["x"] * 0.22
    ry = dims["y"] * 0.22
    ring_offsets = [(cx + rx, cy), (cx - rx, cy), (cx, cy + ry), (cx, cy - ry)]
    ring_probes = []
    for px, py in ring_offsets:
        pr = _probe_ray_intervals(shape, solids, (px, py, 0.0), (0.0, 0.0, 1.0), zmin, zmax)
        s_ints = pr["solid_intervals"]
        starts_at_bottom = bool(s_ints and abs(s_ints[0][0] - zmin) <= 0.05)
        has_open_under = bool(s_ints and s_ints[0][0] > zmin + 0.05)
        has_internal_gap = len(s_ints) >= 2
        ring_probes.append({
            "xy_mm": [round(px, 3), round(py, 3)],
            "solid_intervals_z_mm": s_ints,
            "air_intervals_z_mm": pr["air_intervals"],
            "starts_at_bottom": starts_at_bottom,
            "open_underside": has_open_under,
            "has_internal_gap": has_internal_gap,
        })

    # Interpret center Z probe
    center_starts_at_bottom = bool(z_solids and abs(z_solids[0][0] - zmin) <= 0.05)
    center_open_underside = bool(z_solids and z_solids[0][0] > zmin + 0.05)
    center_has_internal_gap = len(z_solids) >= 2

    measured: dict[str, Any] = {
        "bbox_mm": bbox,
        "dimensions_mm": dims,
        "total_volume_mm3": total_volume,
        "bbox_volume_mm3": bbox_volume,
        "bbox_fill_ratio": fill_ratio,
        "center_z_probe_xy_mm": [round(cx, 4), round(cy, 4)],
        "center_z_solid_intervals_mm": z_solids,
        "center_z_air_intervals_mm": z_airs,
    }

    center_reaches_top = bool(z_solids and abs(z_solids[-1][1] - zmax) <= 0.05)
    center_open_top_recess = bool(center_starts_at_bottom and len(z_solids) == 1 and not center_reaches_top)

    cavity_z_mid = cz
    if center_open_underside:
        headroom = round(z_solids[0][0] - zmin, 4)
        top_wall = round(z_solids[0][1] - z_solids[0][0], 4)
        measured["underside_cavity_headroom_mm"] = headroom
        measured["top_wall_thickness_at_center_mm"] = top_wall
        measured["bottom_wall_thickness_at_center_mm"] = 0.0
        cavity_z_mid = zmin + headroom * 0.5
    elif center_has_internal_gap:
        bottom_wall = round(z_solids[0][1] - z_solids[0][0], 4)
        gap_lo = z_solids[0][1]
        gap_hi = z_solids[1][0]
        headroom = round(gap_hi - gap_lo, 4)
        top_wall = round(z_solids[-1][1] - z_solids[-1][0], 4)
        measured["bottom_wall_thickness_at_center_mm"] = bottom_wall
        measured["internal_cavity_headroom_mm"] = headroom
        measured["top_wall_thickness_at_center_mm"] = top_wall
        cavity_z_mid = (gap_lo + gap_hi) / 2.0
    elif center_open_top_recess:
        z_top_solid = z_solids[0][1]
        measured["center_solid_height_mm"] = round(z_top_solid - z_solids[0][0], 4)
        measured["bottom_wall_thickness_at_center_mm"] = round(z_top_solid - z_solids[0][0], 4)
        cavity_z_mid = (z_top_solid + zmax) / 2.0
    elif center_starts_at_bottom and len(z_solids) == 1:
        measured["center_solid_height_mm"] = round(z_solids[0][1] - z_solids[0][0], 4)

    # Horizontal X and Y probes at cavity_z_mid to measure side wall thickness & interior span
    probe_x = _probe_ray_intervals(shape, solids, (0.0, cy, cavity_z_mid), (1.0, 0.0, 0.0), xmin, xmax)
    probe_y = _probe_ray_intervals(shape, solids, (cx, 0.0, cavity_z_mid), (0.0, 1.0, 0.0), ymin, ymax)
    measured["horizontal_probe_z_mm"] = round(cavity_z_mid, 4)
    measured["horizontal_x_solid_intervals_mm"] = probe_x["solid_intervals"]
    measured["horizontal_y_solid_intervals_mm"] = probe_y["solid_intervals"]

    # Check if center at cavity_z_mid is in air and enclosed by opposing side walls
    center_in_air_at_probe = not _point_in_any_solid(solids, cx, cy, cavity_z_mid)
    x_has_neg_wall = any(iv[1] <= cx + 1e-3 for iv in probe_x["solid_intervals"])
    x_has_pos_wall = any(iv[0] >= cx - 1e-3 for iv in probe_x["solid_intervals"])
    y_has_neg_wall = any(iv[1] <= cy + 1e-3 for iv in probe_y["solid_intervals"])
    y_has_pos_wall = any(iv[0] >= cy - 1e-3 for iv in probe_y["solid_intervals"])
    enclosed_horizontally_x = center_in_air_at_probe and x_has_neg_wall and x_has_pos_wall
    enclosed_horizontally_y = center_in_air_at_probe and y_has_neg_wall and y_has_pos_wall

    side_open_directions: list[str] = []
    if center_in_air_at_probe:
        if not x_has_neg_wall:
            side_open_directions.append("-x")
        if not x_has_pos_wall:
            side_open_directions.append("+x")
        if not y_has_neg_wall:
            side_open_directions.append("-y")
        if not y_has_pos_wall:
            side_open_directions.append("+y")

    wall_samples: list[float] = []
    if len(probe_x["solid_intervals"]) >= 2:
        w_neg = probe_x["solid_intervals"][0][1] - probe_x["solid_intervals"][0][0]
        w_pos = probe_x["solid_intervals"][-1][1] - probe_x["solid_intervals"][-1][0]
        span_x = probe_x["solid_intervals"][-1][0] - probe_x["solid_intervals"][0][1]
        measured["side_wall_thickness_x_mm"] = [round(w_neg, 4), round(w_pos, 4)]
        measured["interior_span_x_mm"] = round(span_x, 4)
        wall_samples.extend([w_neg, w_pos])
    if len(probe_y["solid_intervals"]) >= 2:
        w_neg = probe_y["solid_intervals"][0][1] - probe_y["solid_intervals"][0][0]
        w_pos = probe_y["solid_intervals"][-1][1] - probe_y["solid_intervals"][-1][0]
        span_y = probe_y["solid_intervals"][-1][0] - probe_y["solid_intervals"][0][1]
        measured["side_wall_thickness_y_mm"] = [round(w_neg, 4), round(w_pos, 4)]
        measured["interior_span_y_mm"] = round(span_y, 4)
        wall_samples.extend([w_neg, w_pos])
    if wall_samples:
        measured["min_measured_side_wall_mm"] = round(min(wall_samples), 4)
        measured["max_measured_side_wall_mm"] = round(max(wall_samples), 4)

    # Determine underside closure status & overall classification
    ring_open_count = sum(1 for p in ring_probes if p["open_underside"])
    ring_closed_count = sum(1 for p in ring_probes if p["starts_at_bottom"])
    ring_internal_gap_count = sum(1 for p in ring_probes if p["has_internal_gap"])

    opening_direction: str | None = None
    unverified_notes: list[str] = []
    if total_internal_voids > 0:
        classification = "sealed_internal_void"
        underside_closure = "closed_by_face" if center_starts_at_bottom else "mixed_or_partial"
        summary = (
            f"Sealed internal void detected: {total_internal_voids} closed inner shell(s) "
            f"inside {len(solids)} solid(s). A bottom face closes the underside at Z={zmin:g} mm."
        )
    elif center_open_underside or (ring_open_count >= 2 and not center_starts_at_bottom):
        classification = "open_cavity"
        opening_direction = "-z"
        underside_closure = "open" if not center_starts_at_bottom else "mixed_or_partial"
        headroom_str = (
            f" Measured center headroom is {measured['underside_cavity_headroom_mm']:g} mm"
            f" from seating plane Z={zmin:g} mm"
            if "underside_cavity_headroom_mm" in measured
            else ""
        )
        wall_str = (
            f" with {measured['top_wall_thickness_at_center_mm']:g} mm top wall thickness."
            if "top_wall_thickness_at_center_mm" in measured
            else "."
        )
        summary = (
            f"Open underside cavity confirmed in saved geometry (no closing bottom face at Z={zmin:g} mm)."
            f"{headroom_str}{wall_str}"
        )
    elif center_open_top_recess and (enclosed_horizontally_x or enclosed_horizontally_y):
        classification = "open_cavity"
        opening_direction = "+z"
        underside_closure = "closed_by_face"
        depth = round(zmax - z_solids[0][1], 4)
        measured["top_cavity_depth_mm"] = depth
        summary = (
            f"Open top cavity confirmed in saved geometry (opens at +Z; bottom face closes Z={zmin:g} mm). "
            f"Measured center cavity depth is {depth:g} mm with "
            f"{measured['bottom_wall_thickness_at_center_mm']:g} mm bottom floor thickness."
        )
    elif (center_has_internal_gap or ring_internal_gap_count >= 2) and side_open_directions and (
        enclosed_horizontally_x or enclosed_horizontally_y or x_has_neg_wall or x_has_pos_wall or y_has_neg_wall or y_has_pos_wall
    ):
        classification = "open_cavity"
        opening_direction = side_open_directions[0]
        measured["side_open_directions"] = side_open_directions
        underside_closure = "closed_by_face" if center_starts_at_bottom else "mixed_or_partial"
        dirs_label = ", ".join(d.upper() for d in side_open_directions)
        summary = (
            f"Side-opening cavity confirmed in saved geometry (opens toward {dirs_label}; "
            f"bottom face closes Z={zmin:g} mm, 0 sealed internal void shells)."
        )
    elif center_has_internal_gap or ring_internal_gap_count >= 2:
        classification = "enclosed_or_bridged_cavity"
        underside_closure = "closed_by_face" if center_starts_at_bottom else "mixed_or_partial"
        summary = (
            f"Internal air gap detected above a closing lower wall at Z={zmin:g} mm "
            f"(internal_void_shell_count={total_internal_voids})."
        )
    elif (
        center_starts_at_bottom
        and center_reaches_top
        and len(z_solids) == 1
        and ring_open_count == 0
        and ring_internal_gap_count == 0
        and len(probe_x["solid_intervals"]) <= 1
        and len(probe_y["solid_intervals"]) <= 1
    ):
        classification = "solid_filled"
        underside_closure = "closed_by_face"
        summary = (
            f"Solid filled body across center and offset probes from Z={zmin:g} mm to Z={zmax:g} mm "
            f"(bottom face closes Z={zmin:g} mm; 0 internal void shells)."
        )
    else:
        classification = "indeterminate"
        underside_closure = (
            "closed_by_face" if center_starts_at_bottom and ring_open_count == 0
            else ("open" if not center_starts_at_bottom and ring_closed_count == 0 else "mixed_or_partial")
        )
        summary = (
            "Axis-aligned probes found mixed solid/open regions; slice with an explicit section plane "
            "to visually confirm the interior."
        )
        unverified_notes.append(
            "Center and quarter-offset axial probes did not unanimously match a simple single-cavity or fully-solid profile."
        )

    if len(solids) > 1:
        unverified_notes.append(
            f"Model contains {len(solids)} separate solids; axial probes test the combined assembly footprint."
        )
    unverified_notes.append(
        "Wall thickness and headroom values are measured along axis-aligned center probes of the saved B-rep "
        "(horizontal X/Y wall values are chord spans at horizontal_probe_z_mm and may exceed surface-normal thickness on curved domes); "
        "confirm local wall geometry with a cutaway section."
    )

    mid_x = round(cx, 3)
    return {
        "provenance": "saved_brep_geometry",
        "method": "occt_brep_shell_topology_and_axial_ray_probes",
        "classification": classification,
        "summary": summary,
        "solid_count": len(solids),
        "shell_count": total_shell_count,
        "internal_void_shell_count": total_internal_voids,
        "internal_voids": internal_voids,
        "underside_closure": underside_closure,
        **({"opening_direction": opening_direction} if opening_direction is not None else {}),
        "measured_facts": measured,
        "ring_probes": ring_probes,
        "unverified_notes": unverified_notes,
        "next_inspection_steps": [
            f"agentcad render <file> --view iso,bottom,lower_iso --section x={mid_x:g} — render B-rep cutaway and underside PNG evidence",
            f"agentcad viewer configure --section x={mid_x:g} --camera lower_iso — slice the live canonical 3D viewer interactively",
        ],
    }
